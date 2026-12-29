/**
 * Sales & Stock Composition Analysis for Purchase Plan
 * Standalone JavaScript View
 */

document.addEventListener('DOMContentLoaded', async () => {
    resetPurchasePlanTopStats();
    await initPurchasePlanFilters();
    loadPurchasePlanReportData();
});

function resetPurchasePlanTopStats() {
    const ids = ['stat-sales-weight', 'stat-provision-weight', 'stat-shop-weight', 'stat-turn-weight', 'stat-shop-turn-weight'];
    ids.forEach(id => {
        const el = document.getElementById(id);
        if (el) el.textContent = '-';
    });
    const factorLabel = document.getElementById('purchase-plan-fy-factor-label');
    if (factorLabel) factorLabel.textContent = 'Loading factor...';
    stylePurchasePlanTurn(document.getElementById('stat-turn-weight'), false, 'text-amber-600');
    stylePurchasePlanTurn(document.getElementById('stat-shop-turn-weight'), false, 'text-violet-600');
}

function stylePurchasePlanTurn(element, includesProjection, defaultColor) {
    if (!element) return;
    element.classList.toggle(defaultColor, !includesProjection);
    element.classList.toggle('text-red-600', includesProjection);
    element.classList.toggle('dark:text-red-300', includesProjection);
    if (includesProjection) {
        element.title = 'Includes sales annualised to 365 days from the first recorded sale for new shops.';
    } else {
        element.removeAttribute('title');
    }
}

let purchasePlanSearch = '';
let purchasePlanZoom = window.getDefaultReportZoom?.() || 1.0;
let purchasePlanSearchTimeout = null;
let appliedPurchasePlanParams = new URLSearchParams();
let latestPurchasePlanSalesDate = '';
const purchasePlanSortKeys = ['label', 'sales_composition', 'stock_composition', 'weight_turn', 'shop_weight_turn'];
const initialPurchasePlanParams = new URLSearchParams(window.location.search);
let purchasePlanSortBy = purchasePlanSortKeys.includes(initialPurchasePlanParams.get('sort_by'))
    ? initialPurchasePlanParams.get('sort_by') : 'label';
let purchasePlanSortOrder = initialPurchasePlanParams.get('sort_order') === 'desc' ? 'desc' : 'asc';
let purchasePlanHierarchyRoot = initialPurchasePlanParams.get('hierarchy_root') || 'section';

let purchasePlanFilterValues = {
    date: '',
    division: 'Gold',
    branch_type: '',
    location_group: '',
    branch_status: '',
    location: '',
    section: '',
    classification: '',
    make: '',
    purity: '',
    search: ''
};

let purchasePlanBranchTypeSelect = null;
let purchasePlanLocationGroupSelect = null;
let purchasePlanBranchStatusSelect = null;
const purchasePlanDefaultBranchTypes = ['FRANCHISE_SHOP', 'SHOP'];
const purchasePlanDefaultBranchStatuses = ['Active', 'In Active'];

function setPurchasePlanDefaultSelection(control, values) {
    if (!control) return;
    document.querySelectorAll(`.${control.containerId}-checkbox`).forEach(checkbox => {
        checkbox.checked = values.includes(checkbox.value);
    });
    control.updateTriggerText();
}

let purchasePlanLocationSelect = null;
let purchasePlanSectionSelect = null;
let purchasePlanClassificationSelect = null;
let purchasePlanMakeSelect = null;
let purchasePlanPuritySelect = null;

function togglePurchasePlanFilters() {
    const sidebar = document.getElementById('purchase-plan-filter-sidebar');
    const button = document.getElementById('purchase-plan-filter-toggle');
    if (!sidebar || !button) return;
    const isHidden = sidebar.style.display !== 'none';
    sidebar.style.display = isHidden ? 'none' : '';
    button.setAttribute('aria-expanded', String(!isHidden));
    const label = isHidden ? 'Show filters' : 'Hide filters';
    button.setAttribute('aria-label', label);
    button.title = label;
}

function adjustPurchasePlanZoom(delta, reset = false) {
    const main = document.getElementById('sales-stock-composition-analysis-for-purchase-plan-main');
    if (!main) return;

    if (reset) {
        purchasePlanZoom = 1.0;
    } else {
        purchasePlanZoom += delta;
    }

    purchasePlanZoom = Math.max(0.7, Math.min(1.5, purchasePlanZoom));
    main.style.zoom = purchasePlanZoom;

    const zoomText = document.getElementById('purchase-plan-zoom-level');
    if (zoomText) zoomText.textContent = `${Math.round(purchasePlanZoom * 100)}%`;
}

function onPurchasePlanSearchInput(val) {
    purchasePlanSearch = (val || '').trim();
    clearTimeout(purchasePlanSearchTimeout);
    purchasePlanSearchTimeout = setTimeout(() => {
        const query = purchasePlanSearch.toLowerCase();
        const rows = document.querySelectorAll('#purchase-plan-composition-table tbody tr');
        rows.forEach(r => {
            if (!query) {
                r.style.display = '';
                return;
            }
            const labelText = r.querySelector('td:first-child')?.textContent?.toLowerCase() || '';
            r.style.display = labelText.includes(query) ? '' : 'none';
        });
    }, 200);
}

function collectPurchasePlanFilterValues() {
    purchasePlanFilterValues.date = document.getElementById('purchase-plan-filter-max-date')?.value || '';
    purchasePlanFilterValues.division = document.getElementById('purchase-plan-filter-division')?.value || '';
    purchasePlanFilterValues.location = purchasePlanLocationSelect ? purchasePlanLocationSelect.getValues().join(',') : '';
    purchasePlanFilterValues.section = purchasePlanSectionSelect ? purchasePlanSectionSelect.getValues().join(',') : '';
    purchasePlanFilterValues.classification = purchasePlanClassificationSelect ? purchasePlanClassificationSelect.getValues().join(',') : '';
    purchasePlanFilterValues.make = purchasePlanMakeSelect ? purchasePlanMakeSelect.getValues().join(',') : '';
    purchasePlanFilterValues.purity = purchasePlanPuritySelect ? purchasePlanPuritySelect.getValues().join(',') : '';
    purchasePlanFilterValues.branch_type = purchasePlanBranchTypeSelect ? purchasePlanBranchTypeSelect.getValues() : [];
    purchasePlanFilterValues.location_group = purchasePlanLocationGroupSelect ? purchasePlanLocationGroupSelect.getValues() : [];
    purchasePlanFilterValues.branch_status = purchasePlanBranchStatusSelect ? purchasePlanBranchStatusSelect.getValues() : [];
    purchasePlanFilterValues.search = purchasePlanSearch;
}

function buildPurchasePlanRequestParams() {
    collectPurchasePlanFilterValues();
    const params = new URLSearchParams();

    const divisionVal = document.getElementById('purchase-plan-filter-division')?.value || '';
    if (divisionVal) params.append('division', divisionVal);

    for (const [key, ctrl] of [
        ['branch_type', purchasePlanBranchTypeSelect],
        ['location_group', purchasePlanLocationGroupSelect],
        ['branch_status', purchasePlanBranchStatusSelect],
        ['branch_id', purchasePlanLocationSelect],
        ['section', purchasePlanSectionSelect],
        ['classification', purchasePlanClassificationSelect],
        ['make', purchasePlanMakeSelect],
        ['purity', purchasePlanPuritySelect]
    ]) {
        for (const v of ctrl?.getValues() || []) params.append(key, v);
    }
    if (purchasePlanFilterValues.search) params.set('search', purchasePlanFilterValues.search);
    if (purchasePlanFilterValues.date) params.set('date', purchasePlanFilterValues.date);
    params.set('sort_by', purchasePlanSortBy);
    params.set('sort_order', purchasePlanSortOrder);
    params.set('hierarchy_root', purchasePlanHierarchyRoot);

    return params;
}

async function getPurchasePlanAuthHeaders() {
    const token = localStorage.getItem('access_token');
    return {
        'Content-Type': 'application/json',
        ...(token ? { 'Authorization': `Bearer ${token}` } : {})
    };
}

function applyPurchasePlanFilterOptions(data) {
    if (!data) return;

    latestPurchasePlanSalesDate = data.dates?.[0] || latestPurchasePlanSalesDate || '';
    const dateInput = document.getElementById('purchase-plan-filter-max-date');
    if (dateInput && !dateInput.value) dateInput.value = latestPurchasePlanSalesDate;

    const divisionSelect = document.getElementById('purchase-plan-filter-division');
    if (divisionSelect) {
        const currentDiv = divisionSelect.value || 'Gold';
        if (data.divisions && data.divisions.length > 0) {
            divisionSelect.innerHTML = '<option value="">All Divisions</option>';
            data.divisions.forEach(div => {
                const opt = document.createElement('option');
                opt.value = div;
                opt.textContent = div;
                divisionSelect.appendChild(opt);
            });
        }
        const targetDiv = currentDiv || 'Gold';
        const matchedOpt = Array.from(divisionSelect.options).find(o => o.value.toLowerCase() === targetDiv.toLowerCase());
        if (matchedOpt) {
            divisionSelect.value = matchedOpt.value;
            purchasePlanFilterValues.division = matchedOpt.value;
        } else if (targetDiv) {
            const opt = document.createElement('option');
            opt.value = targetDiv;
            opt.textContent = targetDiv;
            opt.selected = true;
            divisionSelect.appendChild(opt);
            purchasePlanFilterValues.division = targetDiv;
        }
    }

    if (!purchasePlanBranchTypeSelect) {
        purchasePlanBranchTypeSelect = new CustomMultiSelect({
            containerId: 'purchase-plan-filter-branch-type-container',
            label: 'Branch Type',
            defaultText: 'All Branch Types',
            options: data.branch_types || []
        });
        setPurchasePlanDefaultSelection(purchasePlanBranchTypeSelect, purchasePlanDefaultBranchTypes);
    }

    if (!purchasePlanBranchStatusSelect) {
        purchasePlanBranchStatusSelect = new CustomMultiSelect({
            containerId: 'purchase-plan-filter-branch-status-container',
            label: 'Branch Status',
            defaultText: 'All Branch Statuses',
            options: data.branch_statuses || []
        });
        setPurchasePlanDefaultSelection(purchasePlanBranchStatusSelect, purchasePlanDefaultBranchStatuses);
    }

    if (!purchasePlanLocationSelect) {
        purchasePlanLocationSelect = new CustomMultiSelect({
            containerId: 'purchase-plan-filter-location-container',
            label: 'Location',
            defaultText: 'All Locations',
            options: data.locations || []
        });
    }

    if (!purchasePlanLocationGroupSelect) {
        purchasePlanLocationGroupSelect = new CustomMultiSelect({
            containerId: 'purchase-plan-filter-location-group-container',
            label: 'Location Group',
            defaultText: 'All Location Groups',
            options: data.location_groups || []
        });
    }

    if (!purchasePlanSectionSelect) {
        purchasePlanSectionSelect = new CustomMultiSelect({
            containerId: 'purchase-plan-filter-section-container',
            label: 'Section',
            defaultText: 'All Sections',
            options: data.sections || []
        });
    }

    if (!purchasePlanClassificationSelect) {
        purchasePlanClassificationSelect = new CustomMultiSelect({
            containerId: 'purchase-plan-filter-classification-container',
            label: 'Classification',
            defaultText: 'All Classifications',
            options: data.classifications || []
        });
    }

    if (!purchasePlanMakeSelect) {
        purchasePlanMakeSelect = new CustomMultiSelect({
            containerId: 'purchase-plan-filter-make-container',
            label: 'Make',
            defaultText: 'All Makes',
            options: data.makes || []
        });
    }

    if (!purchasePlanPuritySelect) {
        purchasePlanPuritySelect = new CustomMultiSelect({
            containerId: 'purchase-plan-filter-purity-container',
            label: 'Purity',
            defaultText: 'All Purities',
            options: data.purities || []
        });
    }
}

async function initPurchasePlanFilters() {
    const optionsEl = document.getElementById('purchase-plan-filter-options-data');
    if (optionsEl) {
        try {
            const initialOptions = JSON.parse(optionsEl.textContent || '{}');
            if (initialOptions && Object.keys(initialOptions).length > 0) {
                applyPurchasePlanFilterOptions(initialOptions);
                return;
            }
        } catch (e) {
            console.warn('Could not parse initial purchase plan filter options:', e);
        }
    }

    try {
        const headers = await getPurchasePlanAuthHeaders();
        const response = await fetch('/api/sales-stock-composition-analysis-for-purchase-plan/options', { headers });
        if (!response.ok) return;

        const data = await response.json();
        applyPurchasePlanFilterOptions(data);
    } catch (err) {
        console.error('Failed to initialize purchase plan filters:', err);
    }
}

let purchasePlanPendingLoads = 0;

function updatePurchasePlanLoading(change) {
    purchasePlanPendingLoads += change;
    const loading = purchasePlanPendingLoads > 0;
    document.getElementById('purchase-plan-info-loading').hidden = !loading;
    document.getElementById('purchase-plan-info-summary').hidden = loading;
    document.getElementById('purchase-plan-report-progress')?.classList.toggle('hidden', !loading);
}

async function loadPurchasePlanReportData(requestParams = null) {
    const container = document.getElementById('view-sales-stock-composition-analysis-for-purchase-plan');
    const tableArea = document.getElementById('purchase-plan-table-area');

    if (!container) return;

    resetPurchasePlanTopStats();
    if (tableArea) tableArea.classList.add('opacity-50', 'pointer-events-none');
    updatePurchasePlanLoading(1);

    if (!container.querySelector('table')) {
        container.innerHTML = `
            <div class="h-full flex flex-col items-center justify-center p-12 text-center text-gray-500">
                <span class="material-symbols-outlined text-4xl text-primary animate-spin mb-3">progress_activity</span>
                <p class="text-sm font-bold text-gray-700 dark:text-gray-200">Loading Sales &amp; Stock Composition Analysis for Purchase Plan...</p>
                <p class="mt-1 text-xs text-gray-400">Fetching report data via AJAX...</p>
            </div>
        `;
    }

    try {
        const params = requestParams || buildPurchasePlanRequestParams();
        const headers = await getPurchasePlanAuthHeaders();

        const response = await fetch(`/partial/sales-stock-composition-analysis-for-purchase-plan?${params.toString()}`, { headers });
        if (!response.ok) throw new Error('Unable to load report');
        const html = await response.text();
        container.innerHTML = html;
        appliedPurchasePlanParams = new URLSearchParams(params);

        const statsScript = document.getElementById('partial-purchase-plan-stats-data');
        if (statsScript) {
            try {
                const stats = JSON.parse(statsScript.textContent || '{}');
                updatePurchasePlanTopStats(stats);
            } catch (parseErr) {
                console.warn('Could not parse partial purchase plan stats:', parseErr);
                resetPurchasePlanTopStats();
            }
        } else {
            resetPurchasePlanTopStats();
        }

        const searchInput = document.getElementById('purchase-plan-report-search');
        if (searchInput && searchInput.value) {
            onPurchasePlanSearchInput(searchInput.value);
        }
    } catch (err) {
        console.error('Failed to load purchase plan report:', err);
        container.innerHTML = `<div class="p-8 text-center text-red-500 font-bold">Failed to load data: ${err.message}</div>`;
        resetPurchasePlanTopStats();
    } finally {
        if (tableArea) tableArea.classList.remove('opacity-50', 'pointer-events-none');
        updatePurchasePlanLoading(-1);
    }
}

function updatePurchasePlanTopStats(stats) {
    const salesWeightEl = document.getElementById('stat-sales-weight');
    const provisionWeightEl = document.getElementById('stat-provision-weight');
    const shopWeightEl = document.getElementById('stat-shop-weight');
    const turnWeightEl = document.getElementById('stat-turn-weight');
    const shopTurnWeightEl = document.getElementById('stat-shop-turn-weight');
    const factorLabel = document.getElementById('purchase-plan-fy-factor-label');

    if (!stats || Object.keys(stats).length === 0) {
        resetPurchasePlanTopStats();
        return;
    }

    if (salesWeightEl) {
        salesWeightEl.textContent = stats.sales_weight != null
            ? (Number(stats.sales_weight) / 1000).toLocaleString(undefined, { minimumFractionDigits: 3, maximumFractionDigits: 3 })
            : '-';
    }
    if (provisionWeightEl) {
        provisionWeightEl.textContent = stats.provision_weight != null
            ? (Number(stats.provision_weight) / 1000).toLocaleString(undefined, { minimumFractionDigits: 3, maximumFractionDigits: 3 })
            : '-';
    }
    if (shopWeightEl) {
        shopWeightEl.textContent = stats.inshop_weight != null
            ? (Number(stats.inshop_weight) / 1000).toLocaleString(undefined, { minimumFractionDigits: 3, maximumFractionDigits: 3 })
            : 'N/A';
    }
    stylePurchasePlanTurn(turnWeightEl, Boolean(stats.includes_projection && stats.turn_weight != null), 'text-amber-600');
    stylePurchasePlanTurn(shopTurnWeightEl, Boolean(stats.includes_projection && stats.shop_weight_turn != null), 'text-violet-600');
    if (turnWeightEl) {
        turnWeightEl.textContent = stats.turn_weight != null
            ? Number(stats.turn_weight).toFixed(2)
            : (stats.turn_weight === null ? 'N/A' : '-');
    }
    if (shopTurnWeightEl) {
        shopTurnWeightEl.textContent = stats.shop_weight_turn != null
            ? Number(stats.shop_weight_turn).toFixed(2) : 'N/A';
    }
    if (factorLabel && stats.location_factors) {
        const factors = stats.location_factors;
        if (stats.missing_factor) {
            factorLabel.textContent = 'Annualisation unavailable for locations with no transaction date';
        } else if (factors.length === 0) {
            factorLabel.textContent = 'No dated locations';
        } else if (stats.factor != null) {
            const item = factors[0];
            const basis = item.includes_projection ? ` · From ${item.first_sales_date}` : '';
            factorLabel.textContent = `${item.fy_label}${basis} · As on ${item.date} · 365/${item.inclusive_elapsed_days} = ${Number(item.factor).toFixed(4)}`;
        } else {
            const dates = factors.map(item => item.date).sort();
            factorLabel.textContent = `Location-wise factors · ${factors.length} locations · ${dates[0]} to ${dates[dates.length - 1]}`;
        }
    } else if (factorLabel && stats.factor) {
        factorLabel.textContent = stats.cutoff_date
            ? `${stats.fy_label} · As on ${stats.cutoff_date} · 365/${stats.inclusive_elapsed_days} = ${Number(stats.factor).toFixed(4)}`
            : `${stats.fy_label || 'FY'} · Factor: ${Number(stats.factor).toFixed(2)}`;
    }
}

async function togglePurchasePlanBranch(rowElem, path) {
    if (!rowElem) return;
    if (!path && rowElem.dataset.path) {
        try {
            path = JSON.parse(rowElem.dataset.path);
        } catch (e) {
            path = [];
        }
    }
    path = path || [];
    const isExpanded = rowElem.dataset.expanded === 'true';
    const arrow = rowElem.querySelector('.toggle-arrow');
    const depth = path.length;

    if (isExpanded) {
        let next = rowElem.nextElementSibling;
        while (next && next.classList.contains('child-row')) {
            const nextDepth = parseInt(next.dataset.depth || '0', 10);
            if (nextDepth <= depth) break;
            const toRemove = next;
            next = next.nextElementSibling;
            toRemove.remove();
        }
        rowElem.dataset.expanded = 'false';
        if (arrow) {
            arrow.textContent = '▶';
            arrow.style.transform = 'rotate(0deg)';
        }
        return;
    }

    if (arrow) arrow.textContent = '⏳';
    updatePurchasePlanLoading(1);

    try {
        const params = new URLSearchParams(appliedPurchasePlanParams);
        params.set('path', JSON.stringify(path));

        const headers = await getPurchasePlanAuthHeaders();
        const response = await fetch(`/partial/sales-stock-composition-analysis-for-purchase-plan/branch?${params.toString()}`, { headers });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);

        const childHtml = await response.text();
        rowElem.insertAdjacentHTML('afterend', childHtml);

        rowElem.dataset.expanded = 'true';
        if (arrow) {
            arrow.textContent = '▼';
            arrow.style.transform = 'rotate(0deg)';
        }
    } catch (err) {
        console.error('Failed to load child purchase plan rows:', err);
        if (arrow) arrow.textContent = '▶';
    } finally {
        updatePurchasePlanLoading(-1);
    }
}

function collapseAllPurchasePlanBranches() {
    loadPurchasePlanReportData();
}

function applyPurchasePlanFilters() {
    loadPurchasePlanReportData();
}

function sortPurchasePlan(column) {
    if (!purchasePlanSortKeys.includes(column)) return;
    purchasePlanSortOrder = purchasePlanSortBy === column && purchasePlanSortOrder === 'asc' ? 'desc' : 'asc';
    purchasePlanSortBy = column;
    const params = new URLSearchParams(appliedPurchasePlanParams);
    params.set('sort_by', purchasePlanSortBy);
    params.set('sort_order', purchasePlanSortOrder);
    loadPurchasePlanReportData(params);
}

function setPurchasePlanHierarchy(root) {
    if (root === purchasePlanHierarchyRoot) return;
    purchasePlanHierarchyRoot = root;
    const params = new URLSearchParams(appliedPurchasePlanParams);
    params.set('hierarchy_root', root);
    params.delete('path');
    loadPurchasePlanReportData(params);
}

function resetPurchasePlanFilters() {
    const dateSelect = document.getElementById('purchase-plan-filter-max-date');
    if (dateSelect) dateSelect.value = latestPurchasePlanSalesDate;

    const divisionSelect = document.getElementById('purchase-plan-filter-division');
    if (divisionSelect) {
        const goldOpt = Array.from(divisionSelect.options).find(o => o.value.toLowerCase() === 'gold');
        divisionSelect.value = goldOpt ? goldOpt.value : 'Gold';
        purchasePlanFilterValues.division = divisionSelect.value;
    }

    if (purchasePlanBranchTypeSelect) purchasePlanBranchTypeSelect.reset();
    if (purchasePlanLocationGroupSelect) purchasePlanLocationGroupSelect.reset();
    if (purchasePlanBranchStatusSelect) purchasePlanBranchStatusSelect.reset();
    setPurchasePlanDefaultSelection(purchasePlanBranchTypeSelect, purchasePlanDefaultBranchTypes);
    setPurchasePlanDefaultSelection(purchasePlanBranchStatusSelect, purchasePlanDefaultBranchStatuses);
    if (purchasePlanLocationSelect) purchasePlanLocationSelect.reset();
    if (purchasePlanSectionSelect) purchasePlanSectionSelect.reset();
    if (purchasePlanClassificationSelect) purchasePlanClassificationSelect.reset();
    if (purchasePlanMakeSelect) purchasePlanMakeSelect.reset();
    if (purchasePlanPuritySelect) purchasePlanPuritySelect.reset();

    const searchInput = document.getElementById('purchase-plan-report-search');
    if (searchInput) searchInput.value = '';
    purchasePlanSearch = '';
    purchasePlanSortBy = 'label';
    purchasePlanSortOrder = 'asc';

    loadPurchasePlanReportData();
}

async function exportPurchasePlanToExcel() {
    const exportBtn = document.getElementById('btn-export-purchase-plan-excel');
    const label = document.getElementById('purchase-plan-export-btn-label');
    const icon = document.getElementById('purchase-plan-export-btn-icon');

    if (exportBtn) exportBtn.disabled = true;
    if (label) label.textContent = 'Exporting...';
    if (icon) icon.textContent = 'hourglass_empty';

    try {
        const filters = {};
        for (const [key, value] of buildPurchasePlanRequestParams()) {
            if (['date', 'sort_by', 'sort_order', 'hierarchy_root', 'search'].includes(key)) {
                filters[key] = value;
            } else {
                (filters[key] ??= []).push(value);
            }
        }
        const payload = {filters};
        const headers = await getPurchasePlanAuthHeaders();
        const response = await fetch('/api/sales-stock-composition-analysis-for-purchase-plan/export', {
            method: 'POST',
            headers,
            body: JSON.stringify(payload)
        });

        if (!response.ok || !response.headers.get('Content-Disposition')?.includes('attachment')) {
            const error = await response.json().catch(() => ({}));
            throw new Error(error.message || error.error || 'Export failed');
        }
        const link = document.createElement('a');
        link.href = URL.createObjectURL(await response.blob());
        link.download = 'purchase-plan.xlsx';
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    } catch (err) {
        console.error('Export failed:', err);
        if (window.showToast) {
            window.showToast(`Export error: ${err.message}`, 'error');
        }
    } finally {
        if (exportBtn) exportBtn.disabled = false;
        if (label) label.textContent = 'Export';
        if (icon) icon.textContent = 'download';
    }
}

let purchasePlanSalesChart = null;
let purchasePlanStockChart = null;
let purchasePlanChartRequest = null;
let currentPurchasePlanModalTab = 'compare';
let cachedContributorData = null;

const CHART_COLORS = [
    '#3b82f6', '#10b981', '#f59e0b', '#ef4444', '#8b5cf6',
    '#06b6d4', '#ec4899', '#64748b', '#84cc16', '#f97316', '#a855f7'
];

function switchPurchasePlanModalTab(tab) {
    currentPurchasePlanModalTab = 'compare';
    const salesPanel = document.getElementById('purchase-plan-sales-panel');
    const stockPanel = document.getElementById('purchase-plan-stock-panel');
    if (salesPanel) salesPanel.hidden = false;
    if (stockPanel) stockPanel.hidden = false;

    setTimeout(() => {
        purchasePlanSalesChart?.resize();
        purchasePlanStockChart?.resize();
    }, 60);
}

function renderContributorPanel(type, dataSection, canvasId, frameId, emptyMsgId, listId, subtitleId) {
    const frame = document.getElementById(frameId);
    const canvas = document.getElementById(canvasId);
    const emptyMsg = document.getElementById(emptyMsgId);
    const list = document.getElementById(listId);
    const subtitle = document.getElementById(subtitleId);

    if (list) list.replaceChildren();

    const items = dataSection?.items || [];
    const totalPositive = dataSection?.total_positive_weight ?? items.reduce((sum, item) => sum + item.weight, 0);

    if (subtitle) {
        const totalKg = Number(totalPositive) / 1000;
        subtitle.textContent = `Total: ${totalKg.toLocaleString(undefined, { minimumFractionDigits: 3, maximumFractionDigits: 3 })} kg`;
        if (dataSection?.negative_weight < 0) {
            const negKg = Number(dataSection.negative_weight) / 1000;
            subtitle.textContent += ` · Excl. neg: ${negKg.toFixed(3)} kg`;
        }
    }

    if (!items.length || totalPositive <= 0) {
        if (frame) frame.hidden = true;
        if (emptyMsg) emptyMsg.classList.remove('hidden');
        return null;
    }

    if (emptyMsg) emptyMsg.classList.add('hidden');
    if (frame) frame.hidden = false;

    items.forEach((item, index) => {
        const li = document.createElement('li');
        li.style.display = 'flex';
        li.style.gap = '6px';
        li.style.alignItems = 'flex-start';

        const swatch = document.createElement('span');
        Object.assign(swatch.style, {
            background: CHART_COLORS[index % CHART_COLORS.length],
            width: '9px',
            height: '9px',
            borderRadius: '50%',
            flexShrink: '0',
            marginTop: '3px'
        });

        const pct = totalPositive > 0 ? (item.weight / totalPositive * 100).toFixed(2) : '0.00';
        const label = document.createElement('span');
        label.style.overflowWrap = 'anywhere';
        label.className = 'text-gray-700 dark:text-gray-300';
        label.textContent = `${item.label}: ${Number(item.weight).toFixed(3)} g (${pct}%)`;

        li.append(swatch, label);
        list.append(li);
    });

    if (typeof Chart === 'undefined' || !canvas) return null;

    return new Chart(canvas, {
        type: 'doughnut',
        data: {
            labels: items.map(i => i.label),
            datasets: [{
                data: items.map(i => i.weight),
                backgroundColor: CHART_COLORS.slice(0, items.length),
                borderWidth: 2,
                borderColor: '#ffffff',
                hoverOffset: 6
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            cutout: '52%',
            plugins: {
                legend: { display: false },
                tooltip: {
                    titleFont: { family: getComputedStyle(canvas).fontFamily },
                    bodyFont: { family: getComputedStyle(canvas).fontFamily },
                    callbacks: {
                        label: ctx => {
                            const val = Number(ctx.raw);
                            const p = totalPositive > 0 ? (val / totalPositive * 100).toFixed(2) : '0.00';
                            return ` ${val.toFixed(3)} g (${p}%)`;
                        }
                    }
                }
            }
        }
    });
}

async function openPurchasePlanChart(button) {
    const dialog = document.getElementById('purchase-plan-sales-chart-modal');
    const status = document.getElementById('purchase-plan-sales-chart-status');
    const path = JSON.parse(button.dataset.chartPath || '[]');

    purchasePlanChartRequest?.abort();
    const controller = new AbortController();
    purchasePlanChartRequest = controller;

    purchasePlanSalesChart?.destroy();
    purchasePlanSalesChart = null;
    purchasePlanStockChart?.destroy();
    purchasePlanStockChart = null;

    const salesFrame = document.getElementById('purchase-plan-sales-frame');
    const stockFrame = document.getElementById('purchase-plan-stock-frame');
    if (salesFrame) salesFrame.hidden = true;
    if (stockFrame) stockFrame.hidden = true;

    document.getElementById('purchase-plan-sales-values')?.replaceChildren();
    document.getElementById('purchase-plan-stock-values')?.replaceChildren();

    const titleTarget = path.join(' / ') || 'All Products';
    document.getElementById('purchase-plan-sales-chart-title').textContent = `Top 10 Contributors: ${titleTarget}`;
    if (status) status.textContent = 'Loading sales & stock contributors...';

    const salesPanel = document.getElementById('purchase-plan-sales-panel');
    const stockPanel = document.getElementById('purchase-plan-stock-panel');
    if (salesPanel) salesPanel.hidden = false;
    if (stockPanel) stockPanel.hidden = false;

    if (!dialog.open) dialog.showModal();

    try {
        const params = new URLSearchParams(appliedPurchasePlanParams);
        params.set('path', JSON.stringify(path));

        const response = await fetch(`/api/sales-stock-composition-analysis-for-purchase-plan/contributors?${params}`, {
            headers: await getPurchasePlanAuthHeaders(),
            signal: controller.signal
        });
        if (!response.ok) throw new Error('Unable to load contributors. Please try again.');

        const data = await response.json();
        if (controller.signal.aborted || !dialog.open) return;
        cachedContributorData = data;

        const levelDisplay = (data.level || '').replaceAll('_', ' ');
        if (status) {
            status.textContent = `${levelDisplay} · Cutoff: ${data.cutoff || 'Current'} · Top contributors by weight`;
        }

        const salesSection = data.sales || { items: data.items || [], negative_weight: data.negative_weight, total_positive_weight: data.net_weight };
        const stockSection = data.stock || { items: [], negative_weight: 0, total_positive_weight: 0 };

        purchasePlanSalesChart = renderContributorPanel(
            'sales',
            salesSection,
            'purchase-plan-sales-contributors-chart',
            'purchase-plan-sales-frame',
            'sales-empty-msg',
            'purchase-plan-sales-values',
            'sales-panel-subtitle'
        );

        purchasePlanStockChart = renderContributorPanel(
            'stock',
            stockSection,
            'purchase-plan-stock-contributors-chart',
            'purchase-plan-stock-frame',
            'stock-empty-msg',
            'purchase-plan-stock-values',
            'stock-panel-subtitle'
        );

        requestAnimationFrame(() => {
            purchasePlanSalesChart?.resize();
            purchasePlanStockChart?.resize();
        });
    } catch (err) {
        if (err.name !== 'AbortError' && status) status.textContent = err.message;
    }
}

function openPurchasePlanSalesChart(button) {
    return openPurchasePlanChart(button);
}

document.addEventListener('DOMContentLoaded', () => {
    const dialog = document.getElementById('purchase-plan-sales-chart-modal');
    if (dialog) {
        dialog.addEventListener('close', () => {
            purchasePlanChartRequest?.abort();
            purchasePlanSalesChart?.destroy();
            purchasePlanSalesChart = null;
            purchasePlanStockChart?.destroy();
            purchasePlanStockChart = null;
        });
    }
});

// Window exposures
window.togglePurchasePlanFilters = togglePurchasePlanFilters;
window.adjustPurchasePlanZoom = adjustPurchasePlanZoom;
window.onPurchasePlanSearchInput = onPurchasePlanSearchInput;
window.applyPurchasePlanFilters = applyPurchasePlanFilters;
window.resetPurchasePlanFilters = resetPurchasePlanFilters;
window.collapseAllPurchasePlanBranches = collapseAllPurchasePlanBranches;
window.togglePurchasePlanBranch = togglePurchasePlanBranch;
window.exportPurchasePlanToExcel = exportPurchasePlanToExcel;
window.sortPurchasePlan = sortPurchasePlan;
window.openPurchasePlanChart = openPurchasePlanChart;
window.openPurchasePlanSalesChart = openPurchasePlanSalesChart;
window.switchPurchasePlanModalTab = switchPurchasePlanModalTab;
