let currentZoom = window.getDefaultReportZoom?.() || 1.0;
let makeMultiSelect;
let viewController;

function toggleDesignVariantFilters() {
    const sidebar = document.getElementById('design-variant-filter-sidebar');
    const button = document.getElementById('design-variant-filter-toggle');
    if (!sidebar || !button) return;
    const hide = sidebar.style.display !== 'none';
    sidebar.style.display = hide ? 'none' : '';
    button.setAttribute('aria-expanded', String(!hide));
    button.title = button.ariaLabel = hide ? 'Show filters' : 'Hide filters';
    button.firstElementChild.textContent = hide ? 'filter_alt_off' : 'filter_alt';
}

function adjustZoom(delta, reset = false) {
    const tableArea = document.getElementById('table-area');
    if (!tableArea) return;

    if (reset) {
        currentZoom = 1.0;
    } else {
        currentZoom = Math.min(Math.max(currentZoom + delta, 0.7), 1.5);
    }

    tableArea.style.zoom = currentZoom;
    localStorage.setItem('design-variant-supplier-mapping-zoom', currentZoom);

    const zoomLevel = document.getElementById('zoom-level');
    if (zoomLevel) {
        zoomLevel.textContent = Math.round(currentZoom * 100) + '%';
    }
}

async function loadViewData() {
    const activeView = document.getElementById('view-design-variant-supplier-mapping');
    if (!activeView) return;

    const urlParams = new URLSearchParams(window.location.search);
    const searchParams = urlParams.toString();
    viewController?.abort();
    const controller = new AbortController();
    viewController = controller;
    activeView.setAttribute('aria-busy', 'true');
    const feedback = document.getElementById('design-variant-feedback');
    const message = document.getElementById('design-variant-message');
    const retry = document.getElementById('design-variant-retry');
    feedback.classList.remove('hidden');
    retry.classList.add('hidden');
    message.textContent = 'Updating report…';
    document.getElementById('btn-prev').disabled = document.getElementById('btn-next').disabled = true;

    try {
        const response = await fetch(`/partial/design-variant-supplier-mapping?${searchParams}`, {
            signal: controller.signal,
            headers: {
                'Authorization': `Bearer ${localStorage.getItem('access_token')}`
            }
        });
        if (!response.ok) {
            const errorText = await response.text();
            throw new Error(`Failed to fetch view: ${errorText}`);
        }
        const html = await response.text();
        if (controller !== viewController) return;
        // Preserve the visible report if the server cannot render a replacement.
        if (!html.includes('pagination-meta')) throw new Error('Invalid report response');
        activeView.innerHTML = html;
        feedback.classList.add('hidden');

        const metaDiv = activeView.querySelector('.pagination-meta');
        if (metaDiv) {
            updatePaginationControls(metaDiv.dataset);
            updateLevelBadge(metaDiv.dataset.level);
        }

        const statsScript = activeView.querySelector('#stats-metadata');
        if (statsScript) {
            try {
                const stats = JSON.parse(statsScript.textContent);
                updateHeaderStats(stats);
            } catch (e) {
                console.error('Error parsing stats metadata:', e);
            }
        }
    } catch (error) {
        if (error.name === 'AbortError' || controller !== viewController) return;
        console.error('Error loading view:', error);
        message.textContent = 'Unable to update the report. The previous results are still shown.';
        retry.classList.remove('hidden');
    } finally {
        if (controller === viewController) {
            activeView.setAttribute('aria-busy', 'false');
            const meta = activeView.querySelector('.pagination-meta');
            if (meta) updatePaginationControls(meta.dataset);
        }
    }
}

function updateHeaderStats(stats) {
    if (!stats) return;
    const mappings = {
        'stat-total-designs': stats.total_designs,
        'stat-accepted-designs': stats.accepted_designs,
        'stat-pending-designs': stats.pending_designs,
        'stat-rejected-designs': stats.rejected_designs,
        'stat-avg-delivery-days': stats.avg_delivery_days
    };

    for (const [id, value] of Object.entries(mappings)) {
        const el = document.getElementById(id);
        if (el) {
            el.textContent = value !== undefined && value !== null ? value : '0';
        }
    }

    const barMappings = {
        'stat-accepted-bar': stats.accepted_perc,
        'stat-pending-bar': stats.pending_perc,
        'stat-rejected-bar': stats.rejected_perc
    };

    for (const [id, perc] of Object.entries(barMappings)) {
        const el = document.getElementById(id);
        if (el) el.style.width = (perc || 0) + '%';
        const percent = document.getElementById(id.replace('-bar', '-percent'));
        if (percent) percent.textContent = `${perc || 0}%`;
    }
}

function updateLevelBadge(level) {
    const badge = document.getElementById('current-level-badge');
    if (badge) {
        badge.textContent = level ? level.replace(/_/g, ' ').toUpperCase() : 'PARTY';
    }
}

async function toggleRow(btn, level, value, grandparentValue = null) {
    const tr = btn.closest('tr');
    if (!tr) return;

    const icon = btn.querySelector('.material-symbols-outlined');
    const isExpanded = icon.textContent === 'remove_circle';

    if (isExpanded) {
        let nextTr = tr.nextElementSibling;
        while (nextTr) {
            const nextLevel = nextTr.dataset.level;
            if (level === 'party' && nextLevel === 'party') break;
            if (level === 'collection' && (nextLevel === 'collection' || nextLevel === 'party')) break;

            const toRemove = nextTr;
            nextTr = nextTr.nextElementSibling;
            toRemove.remove();
        }
        icon.textContent = 'add_circle';
        btn.setAttribute('aria-expanded', 'false');
        btn.setAttribute('aria-label', `Expand ${level} ${value}`);
        tr.classList.remove('dv-expanded');
    } else {
        icon.textContent = 'hourglass_empty';
        btn.disabled = true;

        try {
            const urlParams = new URLSearchParams(window.location.search);
            const params = new URLSearchParams(urlParams);
            params.set('parent_level', level);
            params.set('parent_value', value);
            params.set('page', 1);
            if (grandparentValue) params.set('grandparent_value', grandparentValue);

            const response = await fetch(`/partial/design-variant-supplier-mapping?${params.toString()}`, {
                headers: {
                    'Authorization': `Bearer ${localStorage.getItem('access_token')}`
                }
            });

            if (!response.ok) throw new Error('Failed to load children');
            const html = await response.text();

            const template = document.createElement('template');
            template.innerHTML = html;
            const newRows = template.content.querySelectorAll('tr');

            let referenceNode = tr;
            newRows.forEach(newRow => {
                newRow.classList.add('child-row');
                newRow.classList.add('animate-fade-in');
                referenceNode.parentNode.insertBefore(newRow, referenceNode.nextSibling);
                referenceNode = newRow;
            });

            icon.textContent = 'remove_circle';
            btn.setAttribute('aria-expanded', 'true');
            btn.setAttribute('aria-label', `Collapse ${level} ${value}`);
            tr.classList.add('dv-expanded');
        } catch (e) {
            console.error(e);
            icon.textContent = 'error';
        } finally {
            btn.disabled = false;
        }
    }
}

const FILTER_CONFIGS = {
    'location': 'filter-location',
    'division': 'filter-division',
    'group': 'filter-group',
    'purity': 'filter-purity',
    'classification': 'filter-classification',
    'collection': 'filter-collection',
    'section': 'filter-section',
    'party': 'filter-party',
    'classification_owner': 'filter-class-owner',
    'make_owner': 'filter-make-owner',
    'collection_owner': 'filter-coll-owner',
    'search': 'hierarchy-search'
};

function applyGlobalFilters() {
    const urlParams = new URLSearchParams(window.location.search);

    for (const [param, id] of Object.entries(FILTER_CONFIGS)) {
        const el = document.getElementById(id);
        if (!el) continue;

        const val = el.value ? el.value.trim() : '';
        if (val) urlParams.set(param, val);
        else urlParams.delete(param);
    }

    if (makeMultiSelect) {
        const makeVal = makeMultiSelect.getValues().join(',');
        if (makeVal) urlParams.set('make', makeVal);
        else urlParams.delete('make');
    }

    urlParams.set('page', 1);
    updateUrlAndLoad(urlParams);
}

function resetGlobalFilters() {
    const urlParams = new URLSearchParams(window.location.search);

    Object.entries(FILTER_CONFIGS).forEach(([param, id]) => {
        const el = document.getElementById(id);
        if (el) el.value = '';
        urlParams.delete(param);
    });

    if (makeMultiSelect) makeMultiSelect.reset();
    urlParams.delete('make');

    urlParams.set('page', 1);
    updateUrlAndLoad(urlParams);
}

function updateUrlAndLoad(params) {
    const newUrl = `${window.location.pathname}?${params.toString()}`;
    window.history.pushState({ path: newUrl }, '', newUrl);
    loadViewData();
}

function onSearchInput(value) {
    clearTimeout(window.searchTimeout);
    window.searchTimeout = setTimeout(() => {
        applyGlobalFilters();
    }, 500);
}

function updatePaginationControls(meta) {
    const page = parseInt(meta.page) || 1;
    const perPage = parseInt(meta.perPage) || 50;
    const total = parseInt(meta.total) || 0;
    const hasPrev = meta.hasPrev === 'true';
    const hasNext = meta.hasNext === 'true';

    const start = (page - 1) * perPage + 1;
    const end = Math.min(page * perPage, total);
    const infoSpan = document.getElementById('pagination-info');
    if (infoSpan) {
        infoSpan.textContent = total > 0 ? `${start}-${end} of ${total}` : '0-0 of 0';
    }

    const btnPrev = document.getElementById('btn-prev');
    const btnNext = document.getElementById('btn-next');
    if (btnPrev) {
        btnPrev.disabled = !hasPrev;
        btnPrev.onclick = hasPrev ? () => changePage(parseInt(meta.prevNum)) : null;
    }
    if (btnNext) {
        btnNext.disabled = !hasNext;
        btnNext.onclick = hasNext ? () => changePage(parseInt(meta.nextNum)) : null;
    }
}

function changePage(page) {
    if (!page) return;
    const urlParams = new URLSearchParams(window.location.search);
    urlParams.set('page', page);
    updateUrlAndLoad(urlParams);
}

function changePerPage(perPage) {
    const urlParams = new URLSearchParams(window.location.search);
    urlParams.set('per_page', perPage);
    urlParams.set('page', 1);
    updateUrlAndLoad(urlParams);
}

document.addEventListener('DOMContentLoaded', () => {
    if (window.matchMedia('(max-width: 800px)').matches) toggleDesignVariantFilters();
    const tableArea = document.getElementById('table-area');
    if (tableArea) tableArea.style.zoom = currentZoom;

    const zoomLevel = document.getElementById('zoom-level');
    if (zoomLevel) zoomLevel.textContent = Math.round(currentZoom * 100) + '%';

    const urlParams = new URLSearchParams(window.location.search);
    const searchEl = document.getElementById('hierarchy-search');
    if (searchEl && urlParams.get('search')) {
        searchEl.value = urlParams.get('search');
    }

    makeMultiSelect = new CustomMultiSelect({
        containerId: 'filter-make-container',
        label: 'Make',
        defaultText: 'All Makes',
        options: window.designVariantAvailableMakes || []
    });

    const makeVal = urlParams.get('make');
    if (makeVal && makeMultiSelect) {
        const selectedMakes = makeVal.split(',').map(value => value.trim()).filter(Boolean);
        document.querySelectorAll('.filter-make-container-checkbox').forEach(cb => {
            cb.checked = selectedMakes.includes(cb.value);
        });
        makeMultiSelect.updateTriggerText();
    }

    loadViewData();
});
