(function () {
    const endpoint = '/api/auth/me/sidebar-preferences';
    let loaded = false;
    let busy = false;
    let reports = [];
    let defaults = [];
    let saved = null;
    let draft = null;
    let draggedId = null;
    const el = id => document.getElementById(`rc-${id}`);
    const dirty = () => JSON.stringify(saved) !== JSON.stringify(draft);
    const flatten = menus => menus.flatMap(menu => [menu, ...flatten(menu.children || [])]);
    const defaultIds = () => {
        const urls = flatten(defaults).map(menu => (menu.url || '').split(/[?#]/)[0].replace(/\/$/, ''));
        return [...new Set(urls.map(url => reports.find(report => report.href === url)?.id).filter(Boolean))];
    };
    const selectedIds = () => draft === null ? defaultIds() : draft;
    const headers = () => ({ 'Content-Type': 'application/json', Authorization: `Bearer ${localStorage.getItem('access_token')}` });
    const clone = value => value === null ? null : [...value];

    async function readResponse(response, action) {
        let data;
        try {
            data = await response.json();
        } catch {
            throw new Error(`Unable to ${action} your report menu (HTTP ${response.status}). Please retry. If this continues, check the server setup and database migration.`);
        }
        if (!response.ok) throw new Error(data.msg || `Unable to ${action} your report menu (HTTP ${response.status}). Please retry.`);
        return data;
    }

    function icon(name) {
        const span = document.createElement('span');
        span.className = 'material-symbols-outlined';
        span.textContent = name;
        span.setAttribute('aria-hidden', 'true');
        return span;
    }

    function message(text, error = false) {
        el('status').textContent = text;
        el('status').style.color = error ? '#dc2626' : '';
    }

    function accept(data) {
        reports = data.reports;
        defaults = data.default_menus;
        saved = clone(data.report_ids);
        draft = clone(saved);
        loaded = true;
        render();
    }

    function setBusy(value) {
        busy = value;
        el('controls').disabled = value || !loaded;
    }

    function changed() {
        render();
        message(dirty() ? 'Unsaved changes. Save to update your sidebar.' : defaultMessage());
    }

    function defaultMessage() {
        return draft === null
            ? ''
            : 'Your personal report shortcuts are up to date.';
    }

    function toggle(id, checked) {
        const ids = [...selectedIds()];
        draft = checked ? [...ids, id] : ids.filter(value => value !== id);
        changed();
    }

    function move(id, toIndex, focusAction) {
        const ids = [...selectedIds()];
        const from = ids.indexOf(id);
        if (from < 0 || toIndex < 0 || toIndex >= ids.length || from === toIndex) return;
        ids.splice(from, 1);
        ids.splice(toIndex, 0, id);
        draft = ids;
        changed();
        if (focusAction) {
            const row = [...el('selected').children].find(item => item.dataset.id === id);
            const button = row?.querySelector(`[data-action="${focusAction}"]`);
            (button && !button.disabled ? button : row?.querySelector('[data-action="handle"]'))?.focus();
        }
    }

    function actionButton(label, symbol, action, onClick, disabled = false) {
        const button = document.createElement('button');
        button.type = 'button';
        button.title = label;
        button.setAttribute('aria-label', label);
        button.dataset.action = action;
        button.append(icon(symbol));
        button.disabled = disabled;
        button.addEventListener('click', onClick);
        return button;
    }

    function renderAvailable() {
        const query = el('search').value.trim().toLowerCase();
        const selected = new Set(selectedIds());
        const filtered = reports.filter(report => `${report.title} ${report.category}`.toLowerCase().includes(query));
        const fragment = document.createDocumentFragment();
        let category;
        filtered.forEach(report => {
            if (category !== report.category) {
                category = report.category;
                const heading = document.createElement('h4');
                heading.className = 'rc-category';
                heading.textContent = category;
                fragment.append(heading);
            }
            const label = document.createElement('label');
            label.className = 'rc-report';
            const checkbox = document.createElement('input');
            checkbox.type = 'checkbox';
            checkbox.checked = selected.has(report.id);
            checkbox.setAttribute('aria-label', `Show ${report.title} in sidebar`);
            checkbox.addEventListener('change', () => {
                toggle(report.id, checkbox.checked);
                // Rendering replaces the checkbox; keep keyboard navigation in place.
                [...el('available').querySelectorAll('input')]
                    .find(input => input.getAttribute('aria-label') === checkbox.getAttribute('aria-label'))?.focus();
            });
            const title = document.createElement('span');
            title.textContent = report.title;
            label.append(checkbox, icon(report.icon), title);
            fragment.append(label);
        });
        if (!filtered.length) {
            const empty = document.createElement('p');
            empty.textContent = reports.length ? 'No matching reports.' : 'No reports are available for your account.';
            fragment.append(empty);
        }
        el('available').replaceChildren(fragment);
        el('available-count').textContent = `(${filtered.length})`;
    }

    function clearDropMarks() {
        el('selected').querySelectorAll('.rc-sort-row').forEach(row => row.classList.remove('rc-drop-before', 'rc-drop-after'));
    }

    function renderSelected() {
        const ids = selectedIds();
        const fragment = document.createDocumentFragment();
        ids.forEach((id, index) => {
            const report = reports.find(item => item.id === id);
            if (!report) return;
            const row = document.createElement('li');
            row.className = 'rc-sort-row';
            row.dataset.id = id;
            const handle = actionButton(`Drag ${report.title} to sort`, 'drag_indicator', 'handle', () => {});
            handle.className = 'rc-handle';
            // Pointer capture supports mouse, pen, and touch without relying on
            // browser-specific HTML drag behavior on buttons.
            let origin = null;
            let dragging = false;
            function dropTarget(event) {
                const target = document.elementFromPoint(event.clientX, event.clientY)?.closest('.rc-sort-row');
                return target && el('selected').contains(target) ? target : null;
            }
            function endDrag() {
                origin = null;
                dragging = false;
                draggedId = null;
                row.classList.remove('rc-dragging');
                clearDropMarks();
            }
            handle.addEventListener('pointerdown', event => {
                if (busy || event.button !== 0) return;
                event.preventDefault();
                handle.focus();
                origin = { x: event.clientX, y: event.clientY };
                handle.setPointerCapture(event.pointerId);
            });
            handle.addEventListener('pointermove', event => {
                if (!origin) return;
                if (!dragging && Math.hypot(event.clientX - origin.x, event.clientY - origin.y) < 5) return;
                dragging = true;
                draggedId = id;
                row.classList.add('rc-dragging');
                clearDropMarks();
                const target = dropTarget(event);
                if (!target || target === row) return;
                const bounds = target.getBoundingClientRect();
                target.classList.add(event.clientY < bounds.top + bounds.height / 2 ? 'rc-drop-before' : 'rc-drop-after');
                const listBounds = el('selected').getBoundingClientRect();
                if (event.clientY < listBounds.top + 30) el('selected').scrollTop -= 12;
                if (event.clientY > listBounds.bottom - 30) el('selected').scrollTop += 12;
            });
            handle.addEventListener('pointerup', event => {
                const target = dragging ? dropTarget(event) : null;
                const movingId = draggedId;
                endDrag();
                if (!target || target === row || busy) return;
                const remaining = selectedIds().filter(value => value !== movingId);
                const targetIndex = remaining.indexOf(target.dataset.id);
                const bounds = target.getBoundingClientRect();
                if (targetIndex >= 0) move(movingId, targetIndex + (event.clientY >= bounds.top + bounds.height / 2 ? 1 : 0), 'handle');
            });
            handle.addEventListener('pointercancel', endDrag);
            handle.addEventListener('lostpointercapture', endDrag);
            const title = document.createElement('span');
            title.className = 'rc-sort-title';
            title.textContent = report.title;
            row.append(handle, title,
                actionButton(`Move ${report.title} up`, 'arrow_upward', 'up', () => move(id, index - 1, 'up'), index === 0),
                actionButton(`Move ${report.title} down`, 'arrow_downward', 'down', () => move(id, index + 1, 'down'), index === ids.length - 1),
                actionButton(`Remove ${report.title}`, 'close', 'remove', () => {
                    toggle(id, false);
                    el('selected').querySelector('button')?.focus();
                }));
            fragment.append(row);
        });
        if (!ids.length) {
            const empty = document.createElement('li');
            empty.textContent = 'No report shortcuts selected. Report Center and Settings remain available.';
            fragment.append(empty);
        }
        el('selected').replaceChildren(fragment);
        el('selected-count').textContent = `(${ids.length})`;
    }

    function renderPreview() {
        const items = draft === null ? flatten(defaults).filter(item => item.url?.startsWith('/') && !['/settings', '/report-menu'].includes(item.url))
            : selectedIds().map(id => reports.find(report => report.id === id));
        el('preview-icons').replaceChildren(...items.map(item => {
            const span = icon(item.icon || 'article');
            span.title = item.title;
            span.removeAttribute('aria-hidden');
            span.setAttribute('role', 'img');
            span.setAttribute('aria-label', item.title);
            return span;
        }));
    }

    function render() {
        // Preserve list scroll positions when toggling or sorting long menus.
        const availableScroll = el('available').scrollTop;
        const selectedScroll = el('selected').scrollTop;
        renderAvailable();
        renderSelected();
        renderPreview();
        el('available').scrollTop = availableScroll;
        el('selected').scrollTop = selectedScroll;
        el('save').disabled = !dirty();
        el('cancel').disabled = !dirty();
        el('reset').disabled = draft === null;
    }

    window.loadReportMenuSettings = async function () {
        if (loaded || busy) return;
        setBusy(true);
        el('retry').hidden = true;
        try {
            const response = await fetch(endpoint, { headers: headers(), cache: 'no-store' });
            const data = await readResponse(response, 'load');
            accept(data);
            message(defaultMessage());
        } catch (error) {
            message(error.message, true);
            el('retry').hidden = false;
        } finally {
            setBusy(false);
        }
    };

    document.addEventListener('DOMContentLoaded', () => {
        if (!el('controls')) return;
        el('search').addEventListener('input', renderAvailable);
        el('retry').addEventListener('click', window.loadReportMenuSettings);
        el('cancel').addEventListener('click', () => {
            draft = clone(saved);
            changed();
        });
        el('reset').addEventListener('click', () => {
            draft = null;
            changed();
        });
        el('save').addEventListener('click', async () => {
            if (busy || !dirty()) return;
            setBusy(true);
            message('Saving your report menu…');
            try {
                const response = await fetch(endpoint, {
                    method: draft === null ? 'DELETE' : 'PUT', headers: headers(),
                    ...(draft === null ? {} : { body: JSON.stringify({ report_ids: draft }) })
                });
                const data = await readResponse(response, 'save');
                accept(data);
                message('Saved. Your sidebar has been updated.');
                await window.reloadSidebar?.();
            } catch (error) {
                message(error.message, true);
            } finally {
                setBusy(false);
            }
        });
        window.addEventListener('beforeunload', event => {
            if (dirty()) {
                event.preventDefault();
                event.returnValue = '';
            }
        });
    });
})();
