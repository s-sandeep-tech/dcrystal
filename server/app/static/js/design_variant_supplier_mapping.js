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

let designGalleryState = null;

function designGalleryCard(design) {
    const card = document.createElement('figure');
    card.className = 'dv-gallery-card';
    const media = document.createElement('div');
    media.className = 'dv-gallery-media';
    const placeholder = document.createElement('div');
    placeholder.className = 'dv-gallery-placeholder';
    const icon = document.createElement('span');
    icon.className = 'material-symbols-outlined';
    icon.setAttribute('aria-hidden', 'true');
    icon.textContent = 'image_not_supported';
    const message = document.createElement('span');
    message.textContent = 'No image available';
    placeholder.append(icon, message);
    media.append(placeholder);
    if (design.image_url) {
        try {
            const url = new URL(design.image_url);
            if (!['http:', 'https:'].includes(url.protocol)) throw new Error('Invalid image URL');
            const image = document.createElement('img');
            image.alt = `Design ${design.design_no || design.design_uid}`;
            image.loading = 'lazy';
            image.decoding = 'async';
            placeholder.hidden = true;
            image.onerror = () => {
                image.hidden = true;
                placeholder.hidden = false;
                message.textContent = 'Unable to load image';
            };
            image.src = url.href;
            media.append(image);
        } catch (_) {
            message.textContent = 'No image available';
        }
    }
    const caption = document.createElement('figcaption');
    const number = document.createElement('strong');
    number.textContent = design.design_no || design.design_uid;
    caption.append(number);
    if (design.design_name) {
        const name = document.createElement('span');
        name.textContent = design.design_name;
        caption.append(name);
    }
    card.append(media, caption);
    return card;
}

async function loadDesignGalleryPage(page) {
    const state = designGalleryState;
    const modal = document.getElementById('dv-design-gallery');
    if (!state || !modal.open) return;
    state.controller?.abort();
    const controller = new AbortController();
    state.controller = controller;
    state.requestedPage = page;
    const body = document.getElementById('dv-design-gallery-body');
    const grid = document.getElementById('dv-design-gallery-grid');
    const status = document.getElementById('dv-design-gallery-status');
    const retry = document.getElementById('dv-design-gallery-retry');
    const prev = document.getElementById('dv-design-gallery-prev');
    const next = document.getElementById('dv-design-gallery-next');
    body.setAttribute('aria-busy', 'true');
    grid.replaceChildren();
    status.textContent = 'Loading design images…';
    retry.hidden = true;
    prev.disabled = next.disabled = true;
    document.getElementById('dv-design-gallery-pagination').textContent = '';
    const params = new URLSearchParams(state.params);
    params.set('page', page);
    try {
        const response = await fetch(`/api/design-variant-supplier-mapping/design-images?${params}`, {
            headers: { 'Authorization': `Bearer ${localStorage.getItem('access_token')}` },
            signal: controller.signal
        });
        if (!response.ok) throw new Error('Design images unavailable');
        const data = await response.json();
        if (designGalleryState !== state || state.controller !== controller || !modal.open) return;
        if (!Array.isArray(data.designs)) throw new Error('Invalid design images response');
        grid.replaceChildren(...data.designs.map(designGalleryCard));
        status.textContent = data.designs.length ? '' : 'No designs match this selection.';
        state.page = data.page;
        prev.disabled = !data.has_prev;
        next.disabled = !data.has_next;
        const start = data.designs.length ? (data.page - 1) * data.per_page + 1 : 0;
        const end = data.designs.length ? start + data.designs.length - 1 : 0;
        document.getElementById('dv-design-gallery-pagination').textContent =
            `${start.toLocaleString()}–${end.toLocaleString()} of ${data.total.toLocaleString()} designs`;
        body.scrollTop = 0;
    } catch (error) {
        if (error.name === 'AbortError' || designGalleryState !== state || state.controller !== controller) return;
        status.textContent = 'Unable to load design images. Please try again.';
        retry.hidden = false;
    } finally {
        if (designGalleryState === state && state.controller === controller) body.setAttribute('aria-busy', 'false');
    }
}

function openDesignGallery(button) {
    const modal = document.getElementById('dv-design-gallery');
    const params = new URLSearchParams(window.location.search);
    const level = button.dataset.scopeLevel || 'all';
    params.set('scope_level', level);
    const scope = [];
    for (const name of ['party', 'collection', 'section']) {
        params.delete(`scope_${name}`);
        if (level === 'all') continue;
        const value = button.dataset[`scope${name[0].toUpperCase()}${name.slice(1)}`] || 'Unknown';
        params.set(`scope_${name}`, value);
        scope.push(value);
        if (name === level) break;
    }
    designGalleryState?.controller?.abort();
    designGalleryState = { params, page: 1, requestedPage: 1, trigger: button };
    document.getElementById('dv-design-gallery-scope').textContent = scope.length ? scope.join(' › ') : 'All designs matching the current filters';
    modal.showModal();
    loadDesignGalleryPage(1);
}

function setupDesignGallery() {
    const modal = document.getElementById('dv-design-gallery');
    if (!modal) return;
    document.addEventListener('click', event => {
        const button = event.target.closest('[data-design-gallery]');
        if (button && !button.disabled) openDesignGallery(button);
    });
    document.getElementById('dv-design-gallery-close').onclick = () => modal.close();
    document.getElementById('dv-design-gallery-retry').onclick = () => loadDesignGalleryPage(designGalleryState.requestedPage);
    document.getElementById('dv-design-gallery-prev').onclick = () => loadDesignGalleryPage(designGalleryState.page - 1);
    document.getElementById('dv-design-gallery-next').onclick = () => loadDesignGalleryPage(designGalleryState.page + 1);
    modal.addEventListener('click', event => {
        if (event.target !== modal) return;
        const rect = modal.getBoundingClientRect();
        if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) modal.close();
    });
    modal.addEventListener('close', () => {
        const state = designGalleryState;
        state?.controller?.abort();
        designGalleryState = null;
        document.getElementById('dv-design-gallery-grid').replaceChildren();
        if (state?.trigger.isConnected) state.trigger.focus();
    });
}

document.addEventListener('DOMContentLoaded', setupDesignGallery);
