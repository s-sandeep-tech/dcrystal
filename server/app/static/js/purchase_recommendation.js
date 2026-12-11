(() => {
    'use strict';
    const root = document.getElementById('purchase-recommendation');
    const form = document.getElementById('pr-form');
    const status = document.getElementById('pr-status');
    const wrap = document.getElementById('pr-table-wrap');
    const view = document.getElementById('pr-view');
    const search = document.getElementById('pr-search');
    const state = document.getElementById('pr-state');
    const retry = document.getElementById('pr-retry');
    const assumptions = document.getElementById('pr-assumptions');
    const settings = document.getElementById('pr-settings');
    const settingsToggle = document.getElementById('pr-settings-toggle');
    const mobile = matchMedia('(max-width: 760px)');
    const number = new Intl.NumberFormat('en-IN', {maximumFractionDigits: 3});
    const weightNumber = new Intl.NumberFormat('en-IN', {maximumFractionDigits: 6});
    const integer = new Intl.NumberFormat('en-IN', {maximumFractionDigits: 0});
    let params = new URLSearchParams(location.search);
    params.delete('branch_row'); params.delete('branch_page');
    let data = null;
    let controller;
    let branchOptionsController;
    let branchOptionsKey;
    let branchOptions = [];
    let branchMode = params.has('branch_id_all') || !params.has('branch_id') ? 'all' : 'include';
    let branchValues = new Set(params.getAll('branch_id'));
    let branchDetailsController;
    let branchDetailsRow;
    const branchPicker = document.getElementById('pr-branch-picker');
    const branchAll = document.getElementById('pr-branches-all');
    const branchSearch = document.getElementById('pr-branch-search');
    const branchOptionsStatus = document.getElementById('pr-branch-options-status');
    const branchOptionsRetry = document.getElementById('pr-branch-options-retry');
    const policyNames = ['lead_days', 'review_days', 'safety_days', 'minimum_display'];
    const dates = ['start', 'end', 'demand_start', 'demand_end'];
    const fields = [...dates, ...policyNames];
    const shared = [
        ['Product hierarchy', 'label', 'text'], ['ABC pieces', 'abc_pieces', 'text'], ['ABC weight', 'abc_weight', 'text'],
    ];
    const columns = {
        recommendation: [...shared,
            ['Daily pcs', 'daily_pieces'], ['In-shop pcs*', 'available_pieces'],
            ['Cover days', 'cover_days'], ['Target cover days', 'target_cover_days'],
            ['Provisional purchase pcs', 'suggested_pieces', 'int'],
            ['Estimated purchase kg', 'suggested_weight', 'kg'], ['Action / data status', 'action', 'status']],
        gap: [...shared,
            ['Demand sold pcs', 'demand_pieces'], ['Demand sold kg', 'demand_weight', 'kg'],
            ['Sales share %', 'sales_share'], ['In-shop share %', 'stock_share'], ['Mix gap (pp)', 'mix_gap'],
            ['Provision pcs', 'prov_pieces'], ['Provision kg', 'prov_gr_wt', 'kg'], ['Provision share %', 'provision_share'],
            ['Provision shortfall pcs', 'provision_shortfall'], ['Turn: provision (times)', 'provision_turn'],
            ['Turn: in-shop (times)', 'shop_turn'], ['Action / data status', 'action', 'status']],
        details: [...shared,
            ['ABC sold pcs', 'pieces'], ['ABC sold kg', 'weight'], ['ABC value ₹', 'turnover'], ['ABC profit ₹', 'profit'],
            ['Demand days', 'days'], ['Daily pcs', 'daily_pieces'], ['Daily kg', 'daily_weight', 'kg'],
            ['In-shop pcs*', 'available_pieces'], ['In-shop kg*', 'available_weight', 'kg'],
            ['Weight cover days', 'weight_cover_days'], ['Average g/pc', 'average_piece_weight'],
            ['Transit pcs†', 'in_transit'], ['Transit kg†', 'in_transit_wt', 'kg'],
            ['Order-only pcs†', 'order_only'], ['Order-only kg†', 'order_only_wt', 'kg'], ['Request pcs†', 'req_only'],
            ['Confirmed incoming', 'confirmed_incoming'], ['Raw requirement pcs', 'raw_requirement'],
            ['Provisional purchase pcs', 'suggested_pieces', 'int'], ['Estimated purchase kg', 'suggested_weight', 'kg'],
            ['Action / data status', 'action', 'status']],
    };
    function node(tag, value) {
        const result = document.createElement(tag);
        if (value != null) result.textContent = value;
        return result;
    }
    function parentPath() {
        try { const p = JSON.parse(params.get('parent') || '[]'); return Array.isArray(p) ? p : []; }
        catch { return []; }
    }
    function display(value, type) {
        if (value == null) return 'Unknown';
        if (type === 'text' || type === 'status') return String(value);
        if (type === 'int') return integer.format(value);
        return type === 'kg' ? weightNumber.format(value / 1000) : number.format(value);
    }
    function headings(target, cols) {
        const tr = node('tr');
        for (const [title] of cols) { const th = node('th', title); th.scope = 'col'; tr.append(th); }
        target.replaceChildren(tr);
    }
    function setPanel(open) {
        settings.hidden = !open;
        root.classList.toggle('pr-settings-hidden', !open);
        settingsToggle.setAttribute('aria-expanded', String(open));
    }
    function setState(mode, title, message) {
        state.hidden = false;
        state.dataset.state = mode;
        document.getElementById('pr-state-title').textContent = title;
        document.getElementById('pr-state-message').textContent = message;
        retry.hidden = mode !== 'error';
        wrap.hidden = true;
    }
    function updateSummary(total) {
        for (const [id, key, type] of [
            ['pieces', 'suggested_pieces', 'int'], ['weight', 'suggested_weight', 'kg'],
            ['cover', 'cover_days'], ['review', 'incomplete_count', 'int'],
        ]) {
            const stat = document.getElementById(`pr-stat-${id}`);
            stat.textContent = total ? display(total[key], type) : '—';
            stat.title = total?.flags?.join(' ') || '';
        }
        const issues = total?.data_issue_counts || {};
        const reason = total?.stock_unmatched_count ? `${total.stock_unmatched_count} unresolved stock ${total.stock_unmatched_count === 1 ? 'match' : 'matches'}`
            : issues.stock_quantity ? `${issues.stock_quantity} stock quantities missing`
            : issues.stock_invalid ? 'Physical stock quantities are invalid'
            : issues.policy ? 'Enter all three planning day inputs'
            : issues.demand ? 'Sales quantities are incomplete' : 'Inspect branch details for the cause';
        document.getElementById('pr-stat-pieces-note').textContent = total?.suggested_pieces == null && total ? reason : 'pieces · provisional';
        document.getElementById('pr-stat-weight-note').textContent = total?.suggested_weight == null && total
            ? issues.weight && total.suggested_pieces != null ? 'Sold weight per piece is unavailable' : reason : 'kg · gross weight';
        document.getElementById('pr-stat-cover-note').textContent = total?.cover_days == null && total
            ? total.available_pieces == null ? 'Stock quantities or matching incomplete' : 'No valid daily demand to divide by'
            : 'days · overall aggregate';
    }
    function decorateMetric(td, key, value) {
        if (value == null) td.classList.add('pr-unknown');
        if (key === 'suggested_pieces' || key === 'suggested_weight') td.classList.add('pr-quantity');
    }
    function actionCell(td, row) {
        td.className = 'pr-status-cell';
        const badge = node('span', row.action);
        badge.className = 'pr-action';
        if (row.action.startsWith('Urgent')) badge.classList.add('pr-action-urgent');
        else if (row.action.startsWith('Reorder') || row.action === 'Data review') badge.classList.add('pr-action-warning');
        td.replaceChildren(badge);
        const counts = Object.entries(row.data_issue_counts || {}).map(([code, count]) => `${count} × ${data?.issue_labels?.[code] || code}`).join(' · ');
        td.append(node('small', counts || (row.flags.length ? row.flags.join(' ') : 'Provisional: reservations, receipts and supplier constraints unverified.')));
        if (row.flags.length) td.title = row.flags.join(' ');
    }
    function renderBranchOptions() {
        const focusedValue = document.activeElement?.closest('#pr-branch-options input')?.value;
        let focusTarget;
        branchAll.checked = branchMode === 'all' && !branchValues.size;
        branchAll.indeterminate = branchMode === 'all' && !!branchValues.size;
        const labels = new Map(branchOptions.map(option => [option.value, option.label]));
        for (const value of branchValues) if (!labels.has(value)) labels.set(value, `Branch ${value} (selected)`);
        const list = document.getElementById('pr-branch-options'); list.replaceChildren();
        const query = branchSearch.value.toLocaleLowerCase();
        for (const [value, label] of labels) {
            if (!`${label} ${value}`.toLocaleLowerCase().includes(query)) continue;
            const choice = node('label'); choice.className = 'pr-branch-choice';
            const checkbox = node('input'); checkbox.type = 'checkbox'; checkbox.value = value;
            // All is a separate scope choice. Clicking a specific branch starts
            // an explicit inclusion list, rather than silently excluding it.
            // Existing ABC all-except links retain their applied scope until edited.
            checkbox.checked = branchMode === 'all'
                ? branchValues.size > 0 && !branchValues.has(value) : branchValues.has(value);
            checkbox.addEventListener('change', () => {
                if (branchMode === 'all') {
                    branchMode = 'include';
                    branchValues = new Set([value]);
                    renderBranchOptions();
                    return;
                }
                const add = checkbox.checked;
                if (add && branchValues.size >= 100) {
                    checkbox.checked = !checkbox.checked;
                    branchOptionsStatus.textContent = 'Choose up to 100 branches, or use All permitted branches.';
                    return;
                }
                if (add) branchValues.add(value); else branchValues.delete(value);
                renderBranchOptions();
            });
            if (value === focusedValue) focusTarget = checkbox;
            choice.append(checkbox, node('span', label)); list.append(choice);
        }
        if (!list.children.length) list.append(node('p', 'No matching branch names.'));
        const caption = branchMode === 'all' ? (branchValues.size ? 'Saved ABC branch selection' : 'All permitted branches')
            : branchValues.size === 1 ? labels.get([...branchValues][0]) : `${branchValues.size} branches selected`;
        document.getElementById('pr-branch-caption').textContent = caption || 'Choose branches';
        focusTarget?.focus({preventScroll: true});
    }
    async function loadBranchOptions(force = false) {
        const optionsParams = new URLSearchParams(params);
        for (const key of [...policyNames, 'parent', 'branch_id', 'branch_id_all', 'branch_row', 'branch_page']) optionsParams.delete(key);
        for (const key of dates) {
            if (!form.elements[key].value) return;
            optionsParams.set(key, form.elements[key].value);
        }
        const key = optionsParams.toString();
        if (!force && branchOptionsKey === key) return;
        branchOptionsKey = key;
        branchOptionsController?.abort(); branchOptionsController = new AbortController();
        const {signal} = branchOptionsController;
        branchOptionsStatus.textContent = 'Loading branch names…'; branchOptionsRetry.hidden = true;
        try {
            const token = localStorage.getItem('access_token');
            const response = await fetch(`${root.dataset.api}/branches?${optionsParams}`, {signal, cache: 'no-store', headers: token ? {Authorization: `Bearer ${token}`} : {}});
            const payload = await response.json(); if (signal.aborted) return;
            if (!response.ok) throw new Error(payload.message || payload.msg || 'Branch names could not be loaded.');
            branchOptions = payload.data.options;
            branchOptionsStatus.textContent = payload.data.warning || `${branchOptions.length} available branches. Applied with the report filters.`;
            renderBranchOptions();
        } catch (error) {
            if (signal.aborted) return;
            branchOptionsKey = null;
            branchOptionsStatus.textContent = error.message;
            branchOptionsRetry.hidden = false;
        }
    }
    function branchDetails(row) {
        branchDetailsRow = row;
        const page = row.branch_page || 1;
        const total = row.branches_total ?? row.branches.length;
        const start = (page - 1) * 50 + 1;
        document.getElementById('pr-branch-label').textContent = `${row.label} — ${total ? `${start}–${start + row.branches.length - 1} of ${total}` : '0'} branch/product combinations. All quantities are provisional. Report totals include every combination.`;
        const cols = [['Branch / product', 'label', 'text'], ['Sold pcs', 'demand_pieces'], ['In-shop pcs*', 'available_pieces'],
            ['Cover days', 'cover_days'], ['Target pcs', 'target_pieces'], ['Transit pcs†', 'in_transit'],
            ['Order-only pcs†', 'order_only'], ['Request pcs†', 'req_only'], ['Provisional purchase pcs', 'suggested_pieces', 'int'],
            ['Estimated kg', 'suggested_weight', 'kg'], ['Action / data status', 'action', 'status']];
        headings(document.getElementById('pr-branch-head'), cols);
        const body = document.getElementById('pr-branch-body'); body.replaceChildren();
        for (const branch of row.branches) {
            const tr = node('tr');
            for (const [, key, type] of cols) {
                const td = node('td');
                if (key === 'label') {
                    const label = node('div'); label.className = 'pr-branch-identity';
                    const name = node('span', branch.branch_label); name.className = 'pr-branch-name';
                    const product = node('span', branch.product_label); product.className = 'pr-branch-product';
                    label.append(name, product); td.append(label);
                    td.title = `${branch.branch_label} / ${branch.product_label}`;
                } else {
                    td.textContent = display(branch[key], type);
                    decorateMetric(td, key, branch[key]);
                }
                if (type === 'status') actionCell(td, branch);
                tr.append(td);
            }
            body.append(tr);
        }
        const pages = row.branch_pages || 1;
        document.getElementById('pr-branch-pagination').hidden = pages <= 1;
        document.getElementById('pr-branch-page-status').textContent = `Page ${page} of ${pages}`;
        document.getElementById('pr-branch-prev').disabled = page <= 1;
        document.getElementById('pr-branch-next').disabled = page >= pages;
        const dialog = document.getElementById('pr-branches');
        if (!dialog.open) dialog.showModal();
    }
    async function loadBranchPage(page) {
        if (!branchDetailsRow) return;
        branchDetailsController?.abort(); branchDetailsController = new AbortController();
        const {signal} = branchDetailsController;
        const detailsParams = new URLSearchParams(params);
        detailsParams.set('branch_row', JSON.stringify(branchDetailsRow.id));
        detailsParams.set('branch_page', String(page));
        document.getElementById('pr-branch-page-status').textContent = 'Loading branch details…';
        document.getElementById('pr-branch-prev').disabled = true;
        document.getElementById('pr-branch-next').disabled = true;
        try {
            const token = localStorage.getItem('access_token');
            const response = await fetch(`${root.dataset.api}?${detailsParams}`, {signal, cache: 'no-store', headers: token ? {Authorization: `Bearer ${token}`} : {}});
            const payload = await response.json(); if (signal.aborted) return;
            if (!response.ok) throw new Error(payload.message || payload.msg || 'Could not load branch details.');
            const row = payload.data.rows.find(item => JSON.stringify(item.id) === JSON.stringify(branchDetailsRow.id));
            if (!row) throw new Error('This product group is no longer available. Refresh the report.');
            branchDetails(row);
        } catch (error) {
            if (signal.aborted) return;
            branchDetails(branchDetailsRow);
            document.getElementById('pr-branch-page-status').textContent = error.message;
        }
    }
    function render() {
        if (!data) return;
        const cols = columns[view.value]; headings(document.getElementById('pr-head'), cols);
        const body = document.getElementById('pr-body'); body.replaceChildren();
        const rows = data.rows.filter(row => row.label.toLowerCase().includes(search.value.toLowerCase()));
        for (const row of rows) {
            const tr = node('tr');
            for (const [, key, type] of cols) {
                const td = node('td');
                if (key === 'label') {
                    if (!data.leaf) {
                        const open = node('button', `${row.label} ›`); open.type = 'button';
                        open.className = 'pr-product-button';
                        open.addEventListener('click', () => { params.set('parent', JSON.stringify(row.path)); load(); });
                        td.append(open);
                    } else { const label = node('span', row.label); label.className = 'pr-product-button'; td.append(label); }
                    const branches = node('button', 'Inspect branches'); branches.type = 'button';
                    branches.className = 'pr-branch-button';
                    branches.addEventListener('click', () => branchDetails(row)); td.append(branches);
                } else if (key.startsWith('abc_')) {
                    const category = row.categories[key.slice(4)] || 'Unclassified';
                    const badge = node('span', category === 'Unclassified' ? '—' : category);
                    badge.className = `pr-category pr-category-${category.toLowerCase()}`;
                    badge.title = category; td.append(badge);
                }
                else if (key === 'days') td.textContent = data.settings.days;
                else {
                    td.textContent = display(row[key], type);
                    decorateMetric(td, key, row[key]);
                    const reported = key === 'available_pieces' ? row.reported_stock_pieces
                        : key === 'available_weight' ? row.reported_stock_weight : null;
                    if (row[key] == null && reported != null) {
                        td.classList.remove('pr-unknown');
                        td.textContent = display(reported, type);
                        td.append(node('small', 'Reported stock; matching incomplete'));
                        td.title = 'This is the stock source total for this group. It is not substituted for unmatched product stock in purchase calculations.';
                    }
                    if (type === 'status') actionCell(td, row);
                }
                tr.append(td);
            }
            body.append(tr);
        }
        if (!rows.length) { const tr = node('tr'); const td = node('td', 'No matching groups.'); td.colSpan = cols.length; tr.append(td); body.append(tr); }
        state.hidden = true;
        wrap.hidden = false;
        if (!data.rows.length) setState('empty', 'No matching sales or stock', 'Try another sales period, choose branches in Planning inputs, or change product filters in ABC Analysis.');
        document.getElementById('pr-group-count').textContent = `${rows.length} groups`;
        const path = parentPath(); const breadcrumbs = document.getElementById('pr-breadcrumbs'); breadcrumbs.replaceChildren();
        for (let i = 0; i <= path.length; i++) {
            const button = node('button', i === 0 ? 'All filtered products' : data.ancestors[i - 1]?.label || 'Unavailable product group');
            button.type = 'button'; button.disabled = i === path.length;
            button.addEventListener('click', () => { params.set('parent', JSON.stringify(path.slice(0, i))); load(); });
            breadcrumbs.append(button);
        }
        const total = data.total;
        document.getElementById('pr-totals').textContent = total
            ? `Overall filtered scope · ${total.incomplete_count} combinations need data review. Parent cover is an aggregate; inspect branches before buying. Search does not change totals.`
            : 'No orders are created from this report.';
    }
    async function load() {
        controller?.abort(); controller = new AbortController(); const {signal} = controller;
        wrap.hidden = true; data = null;
        status.textContent = 'Loading sales & stock…';
        setState('loading', 'Loading recommendations', 'Reading sales and the latest available stock.');
        updateSummary(null);
        document.getElementById('pr-group-count').textContent = '—';
        document.getElementById('pr-totals').textContent = 'No orders are created from this report.';
        document.getElementById('pr-meta').textContent = '';
        document.getElementById('pr-warnings').textContent = 'Loading planning notes for the current selection…';
        document.getElementById('pr-breadcrumbs').replaceChildren();
        history.replaceState(null, '', `${location.pathname}?${params}`);
        const abc = new URLSearchParams(params); for (const key of [...policyNames, 'demand_start', 'demand_end', 'parent']) abc.delete(key);
        document.getElementById('pr-abc').href = `/sales-xyz-drilldown?${abc}`;
        const scope = [...new Set(abc.keys())].filter(key => !key.endsWith('_set')).map(key => {
            const baseKey = key.replace(/_all$/, '');
            if (key.endsWith('_all') && abc.has(baseKey)) return null;
            const label = baseKey.replace(/_id$/, '').replaceAll('_', ' ');
            const values = abc.getAll(baseKey);
            return abc.has(`${baseKey}_all`) ? `${label}: all${values.length ? ` except ${values.join(', ')}` : ''}`
                : `${label}: ${values.join(', ')}`;
        }).filter(Boolean).join(' · ');
        document.getElementById('pr-scope').textContent = scope;
        document.getElementById('pr-policy-hint').textContent = policyNames.slice(0, 3).some(key => !params.has(key))
            ? 'Enter lead time, review interval and safety stock to calculate quantities.'
            : `Target cover: ${policyNames.slice(0, 3).reduce((sum, key) => sum + Number(params.get(key)), 0)} days. Quantities remain provisional.`;
        try {
            const token = localStorage.getItem('access_token');
            const response = await fetch(`${root.dataset.api}?${params}`, {signal, cache: 'no-store', headers: token ? {Authorization: `Bearer ${token}`} : {}});
            const payload = await response.json().catch(() => ({})); if (signal.aborted) return;
            if (!response.ok) {
                const error = new Error(payload.message || payload.msg || 'The report could not be loaded. Please try again.');
                error.status = response.status;
                throw error;
            }
            data = payload.data;
            const list = node('ul'); for (const warning of data.warnings) list.append(node('li', warning));
            document.getElementById('pr-warnings').replaceChildren(list);
            document.getElementById('pr-meta').textContent = `ABC: ${data.abc_start} to ${data.abc_end}. Demand: ${data.settings.demand_start} to ${data.settings.demand_end} (${data.settings.days} days). Oldest stock row update: ${data.stock_date || 'Unavailable'} (extract freshness unverified). ${data.comparison_scope} *In-shop usability/reservations unverified. †Not deducted from requirements.`;
            status.textContent = `${data.level} · ${data.rows.length} groups`;
            updateSummary(data.total);
            render();
        } catch (error) {
            if (signal.aborted) return;
            document.getElementById('pr-warnings').textContent = 'Detailed planning notes will be available when the report loads successfully.';
            status.textContent = error.status === 401 || error.status === 403 ? 'Access required' : 'Data unavailable';
            const title = error.status === 401 ? 'Please sign in again' : error.status === 403 ? 'Report access is required' : 'Unable to load recommendations';
            const message = error.status === 403 ? 'Your role needs access to Purchase Recommendation, ABC Analysis and Purchase Plan. Ask your administrator to enable these reports.'
                : error.status === 401 ? 'Your session may have expired. Sign in and open the report again.' : error.message;
            setState('error', title, message);
        }
    }
    for (const field of fields) {
        const fallback = field === 'start' || field === 'demand_start' ? params.get('start') || root.dataset.start
            : field === 'end' || field === 'demand_end' ? params.get('end') || root.dataset.end
            : field === 'minimum_display' ? '0' : '';
        form.elements[field].value = params.get(field) ?? fallback;
        if (dates.includes(field)) { form.elements[field].max = root.dataset.end; params.set(field, form.elements[field].value); }
    }
    form.addEventListener('submit', event => {
        event.preventDefault();
        if (branchMode === 'include' && !branchValues.size) {
            branchOptionsStatus.textContent = 'Choose at least one branch, or select All permitted branches.';
            branchPicker.open = true;
            branchAll.focus();
            return;
        }
        params.delete('branch_id'); params.delete('branch_id_all');
        if (branchMode === 'all' && branchValues.size) params.set('branch_id_all', '1');
        for (const value of branchValues) params.append('branch_id', value);
        for (const field of fields) {
            const value = form.elements[field].value; if (value !== '') params.set(field, value); else params.delete(field);
        }
        load();
        loadBranchOptions();
        if (mobile.matches) setPanel(false);
    });
    view.addEventListener('change', render); search.addEventListener('input', render);
    document.getElementById('pr-close').addEventListener('click', () => document.getElementById('pr-branches').close());
    document.getElementById('pr-branches').addEventListener('close', () => branchDetailsController?.abort());
    document.getElementById('pr-branch-prev').addEventListener('click', () => loadBranchPage(branchDetailsRow.branch_page - 1));
    document.getElementById('pr-branch-next').addEventListener('click', () => loadBranchPage(branchDetailsRow.branch_page + 1));
    branchAll.addEventListener('change', () => { branchMode = branchAll.checked ? 'all' : 'include'; branchValues = new Set(); renderBranchOptions(); });
    branchSearch.addEventListener('input', renderBranchOptions);
    branchOptionsRetry.addEventListener('click', () => loadBranchOptions(true));
    for (const field of dates) form.elements[field].addEventListener('change', () => loadBranchOptions());
    settingsToggle.addEventListener('click', () => setPanel(settings.hidden));
    document.getElementById('pr-settings-close').addEventListener('click', () => { setPanel(false); settingsToggle.focus(); });
    mobile.addEventListener('change', event => setPanel(!event.matches));
    document.addEventListener('keydown', event => {
        if (event.key === 'Escape' && mobile.matches && !settings.hidden) { setPanel(false); settingsToggle.focus(); }
    });
    document.getElementById('pr-assumptions-open').addEventListener('click', () => assumptions.showModal());
    document.getElementById('pr-assumptions-close').addEventListener('click', () => assumptions.close());
    retry.addEventListener('click', () => load());
    setPanel(!mobile.matches);
    renderBranchOptions();
    loadBranchOptions();
    load();
})();
