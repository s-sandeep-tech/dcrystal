(() => {
    const find = id => document.getElementById(id);
    const root = find('abc-xyz');
    const form = find('matrix-filters');
    const status = find('matrix-status');
    const search = find('matrix-search');
    const stockFilter = find('matrix-stock-filter');
    const color = find('matrix-color');
    const format = new Intl.NumberFormat('en-IN', {maximumFractionDigits: 2});
    const number = value => value == null ? '—' : format.format(value);
    const metrics = ['count', 'pieces', 'contribution', 'weight', 'turnover', 'profit'];
    const labels = ['Class', 'Product group', 'Pieces', 'Contribution %', 'Weight (kg)', 'Net turnover',
        'Profit / TSK', 'Mean', 'Std dev', 'CV %', 'Active months', 'In-shop pcs', 'Stock kg', 'Provision pcs',
        'Provision kg', 'Gap (pcs)', 'Cover days', 'Cover months', 'Stock status', 'Action', 'Est. excess kg',
        'Valuation', 'Recorded ₹', 'Valued kg', 'Unvalued kg', 'Unvalued pcs', 'Coverage %',
        'Recorded ₹/g', 'Capital %', 'Gap (pp)', 'Discrepancy rows', 'Monthly pieces'];
    const pageSize = 50;
    let data, request, selected, page, sortColumn, direction;

    function append(parent, tag, text) {
        const element = document.createElement(tag);
        element.textContent = text ?? '';
        parent.append(element);
        return element;
    }

    async function get(url, params, signal) {
        const token = localStorage.getItem('access_token');
        const response = await fetch(url + '?' + params, {
            signal, cache: 'no-store', headers: token ? {Authorization: 'Bearer ' + token} : {}
        });
        const body = await response.json();
        if (!response.ok) throw new Error(body.message || body.msg || 'Unable to load report data.');
        return body.data;
    }

    const rollup = rows => rows.reduce((total, row) => {
        total.count++;
        for (const key of metrics.slice(1)) total[key] += Number(row[key]);
        return total;
    }, Object.fromEntries(metrics.map(key => [key, 0])));

    function select(cell) {
        selected = selected === cell ? '' : cell;
        page = 0;
        renderGrid();
        renderDetails();
    }

    function knownSum(rows, key) {
        return number(sumKnown(rows, key));
    }

    const valuationFilter = find('matrix-valuation');
    valuationFilter.onchange = () => { page = 0; renderDetails(); };

    function sumKnown(rows, field) {
        const known = rows.filter(row => row[field] != null);
        return known.length ? known.reduce((sum, row) => sum + Number(row[field]), 0) : null;
    }

    function capital(rows) {
        const amount = sumKnown(rows, 'recorded');
        const valued = sumKnown(rows, 'valued_kg');
        const weight = valued + sumKnown(rows, 'missing_kg');
        const coverage = weight ? number(100 * valued / weight) + '%' : '—';
        const value = amount == null ? '—' : amount >= 1e7 ? '₹' + number(amount / 1e7) + ' Cr' : '₹' + number(amount);
        return {value, coverage};
    }

    function renderCapital(rows) {
        const cards = find('matrix-capital');
        cards.replaceChildren();
        const total = capital(rows);
        const groupValue = cell => capital(rows.filter(row => row.cell === cell)).value;
        const count = state => rows.some(row => row.stock != null)
            ? number(rows.filter(row => row.valuation === state).length) : '—';
        for (const [label, value] of [
            ['Recorded value', total.value], ['Weight coverage', total.coverage],
            ['Unvalued kg', knownSum(rows, 'missing_kg')], ['Unvalued pcs', knownSum(rows, 'missing_pcs')],
            ['Partial groups', count('Partial')], ['Unvalued groups', count('Unvalued')],
            ['AX', groupValue('AX')], ['AZ', groupValue('AZ')], ['CZ', groupValue('CZ')],
            ['Non-moving', groupValue('Non-moving')],
            ['Excess-cover groups', capital(rows.filter(row => row.status === 'Excess cover')).value]
        ]) append(append(cards, 'div', label), 'strong', value);
    }

    function renderInventory() {
        const {inventory, rows} = data;
        renderCapital(rows);
        const dates = [...new Set([inventory.oldest, inventory.newest].filter(Boolean).map(date => date.slice(0, 10)))];
        const banner = find('matrix-stock-date');
        banner.textContent = [dates.length ? 'Stock updates ' + dates.join(' to ') : 'Stock unavailable',
            inventory.warning, 'Low below ' + inventory.low + ' days · Excess above ' + inventory.high + ' days']
            .filter(Boolean).join(' · ');
        banner.classList.toggle('warning', Boolean(inventory.warning));
        const cards = find('matrix-stock-cards');
        cards.replaceChildren();
        const count = predicate => rows.some(row => row.stock != null) ? number(rows.filter(predicate).length) : '—';
        const weight = predicate => knownSum(rows.filter(predicate), 'stock_weight');
        for (const [title, value] of [
            ['In-shop pieces', knownSum(rows, 'stock')],
            ['Stock kg', knownSum(rows, 'stock_weight')],
            ['AX stockouts', count(row => row.cell === 'AX' && row.status === 'Potential stockout')],
            ['A low cover', count(row => row.abc === 'A' && row.status === 'Low cover')],
            ['CZ stock kg', weight(row => row.cell === 'CZ')],
            ['Est. excess kg', knownSum(rows, 'excess_weight')],
            ['Non-moving kg', weight(row => row.cell === 'Non-moving')],
            ['Unavailable groups', number(rows.filter(row => row.stock == null).length)]
        ]) {
            const card = append(cards, 'div', title);
            append(card, 'strong', value);
        }
        stockFilter.replaceChildren(new Option('All statuses', ''));
        for (const status of [...new Set(rows.map(row => row.status))].sort()) stockFilter.add(new Option(status, status));
    }

    function renderGrid() {
        const grid = find('matrix-grid');
        grid.replaceChildren();
        const table = append(grid, 'table');
        const heading = append(append(table, 'thead'), 'tr');
        for (const label of ['ABC', 'X · Stable', 'Y · Variable', 'Z · Irregular']) append(heading, 'th', label);
        const body = append(table, 'tbody');
        const grouped = {};
        for (const row of data.rows) (grouped[row.cell] ??= []).push(row);
        const cells = 'ABC'.split('').flatMap(abc => 'XYZ'.split('').map(xyz => abc + xyz));
        const totals = Object.fromEntries(cells.map(cell => [cell, rollup(grouped[cell] || [])]));
        const max = Math.max(1, ...cells.map(cell => Math.abs(totals[cell][color.value])));
        for (const abc of 'ABC') {
            const row = append(body, 'tr');
            append(row, 'th', abc);
            for (const xyz of 'XYZ') {
                const cell = abc + xyz;
                const total = totals[cell];
                const button = append(append(row, 'td'), 'button');
                button.type = 'button';
                button.style.setProperty('--intensity', (5 + 24 * Math.abs(total[color.value]) / max) + '%');
                button.setAttribute('aria-pressed', String(selected === cell));
                button.onclick = () => select(cell);
                const members = grouped[cell] || [];
                const amount = capital(members);
                const top = append(button, 'div');
                append(top, 'strong', cell);
                append(top, 'span', number(total.count) + (total.count === 1 ? ' group' : ' groups'));
                const middle = append(button, 'div');
                append(middle, 'b', number(total.pieces) + ' pcs');
                append(middle, 'span', number(total.contribution) + '%');
                const bottom = append(button, 'div');
                append(bottom, 'span', 'Stock ' + knownSum(members, 'stock'));
                append(bottom, 'span', amount.value);
                button.title = [
                    'Sold ' + number(total.weight) + ' kg',
                    'Turnover ₹' + number(total.turnover),
                    'Profit ₹' + number(total.profit),
                    'Stock ' + knownSum(members, 'stock_weight') + ' kg',
                    'Provision ' + knownSum(members, 'provision') + ' pcs',
                    'Gap ' + knownSum(members, 'gap') + ' pcs',
                    'Coverage ' + amount.coverage,
                    'Capital share (%) ' + knownSum(members, 'capital_share')
                ].join(' · ');
            }
        }
        const nonmoving = find('matrix-nonmoving');
        nonmoving.textContent = 'Non-moving · ' + (grouped['Non-moving'] || []).length;
        nonmoving.setAttribute('aria-pressed', String(selected === 'Non-moving'));
        const count = (grouped.Unclassified || []).length;
        const unclassified = find('matrix-unclassified');
        unclassified.textContent = `Unclassified · ${count}`;
        unclassified.setAttribute('aria-pressed', String(selected === 'Unclassified'));
        find('mx-all').setAttribute('aria-pressed', String(!selected));
        const total = rollup(data.rows);
        const overview = find('mx-overview');
        overview.replaceChildren();
        const amount = capital(data.rows);
        for (const [label, value] of [
            ['Sold pieces', number(total.pieces)], ['In-shop pieces', knownSum(data.rows, 'stock')],
            ['Recorded capital', amount.value], ['Valuation coverage', amount.coverage]
        ]) append(append(overview, 'div', label), 'strong', value);
        find('matrix-summary').textContent =
            `${number(total.count)} groups · ${number(total.pieces)} pieces · AX ${number(totals.AX.contribution)}% · AZ ${number(totals.AZ.contribution)}% · ${totals.CZ.count} CZ groups`;
    }

    function values(row) {
        return [row.cell, row.labels.join(' / '), row.pieces, row.contribution, row.weight, row.turnover,
            row.profit, row.average, row.deviation, row.cv, row.active, row.stock, row.stock_weight, row.provision,
            row.provision_weight, row.gap, row.cover_days, row.cover_months, row.status, row.action, row.excess_weight,
            row.valuation, row.recorded, row.valued_kg, row.missing_kg, row.missing_pcs, row.coverage,
            row.per_gram, row.capital_share, row.share_gap, row.discrepancies];
    }

    function visibleRows() {
        const query = search.value.trim().toLowerCase();
        return data.rows.filter(row => (!selected || row.cell === selected)
            && (!valuationFilter.value || row.valuation === valuationFilter.value)
            && (!stockFilter.value || stockFilter.value === row.status)
            && row.labels.join(' / ').toLowerCase().includes(query)).sort((left, right) => {
            const a = values(left)[sortColumn], b = values(right)[sortColumn];
            if (a == null || b == null) return (a == null) - (b == null);
            return direction * (sortColumn < 2 || [18, 19, 21].includes(sortColumn) ? a.localeCompare(b) : Number(a) - Number(b));
        });
    }

    function renderDetails() {
        find('matrix-detail-title').textContent = selected ? selected + ' product groups' : 'All product groups';
        const table = find('matrix-detail');
        table.replaceChildren();
        const headings = append(append(table, 'thead'), 'tr');
        const view = find('mx-view').value;
        const visible = index => index < 3 || view === 'All'
            || (view === 'Sales' && (index <= 10 || index === labels.length - 1))
            || (view === 'Inventory' && index >= 11 && index <= 20)
            || (view === 'Valuation' && index >= 21 && index < labels.length - 1);
        labels.forEach((label, index) => {
            if (!visible(index)) return;
            const th = append(headings, 'th');
            if (index === labels.length - 1) { th.textContent = label; return; }
            if (sortColumn === index) th.setAttribute('aria-sort', direction === 1 ? 'ascending' : 'descending');
            append(th, 'button', label).onclick = () => {
                direction = sortColumn === index ? -direction : index < 2 ? 1 : -1;
                sortColumn = index;
                page = 0;
                renderDetails();
            };
        });
        const rows = visibleRows();
        const body = append(table, 'tbody');
        for (const row of rows.slice(page * pageSize, (page + 1) * pageSize)) {
            const tr = append(body, 'tr');
            values(row).forEach((value, index) => {
                if (visible(index)) append(tr, 'td', index < 2 || [18, 19, 21].includes(index) ? value : number(value));
            });
            if (!visible(labels.length - 1)) continue;
            const max = Math.max(1, ...row.monthly.map(Number));
            const trend = row.monthly.map(value => value == null ? '?' :
                '▁▂▃▄▅▆▇█'[Math.max(0, Math.round(7 * Number(value) / max))]).join('');
            const td = append(tr, 'td', trend);
            td.className = 'matrix-sparkline';
            td.title = row.monthly.map((value, i) => data.months[i] + ' ' + number(value)).join(' · ');
            td.setAttribute('aria-label', td.title);
        }
        find('matrix-page').textContent = rows.length
            ? `${page * pageSize + 1}–${Math.min((page + 1) * pageSize, rows.length)} of ${rows.length}` : 'No matching groups';
        find('matrix-prev').disabled = page === 0;
        find('matrix-next').disabled = (page + 1) * pageSize >= rows.length;
    }

    function csvField(value, textField) {
        let text = String(value ?? '');
        if (textField && /^[\s]*[=+\-@\t\r\n]/.test(text)) text = "'" + text;
        return '"' + text.replaceAll('"', '""') + '"';
    }

    find('matrix-download').onclick = () => {
        const headings = [...labels.slice(0, -1), 'Oldest stock update', 'Newest stock update', 'Stock warning', ...data.months];
        const rows = visibleRows().map(row => [...values(row), data.inventory.oldest, data.inventory.newest, data.inventory.warning, ...row.monthly]);
        const csv = [headings, ...rows].map(row => row.map((value, index) => csvField(value, index < 2)).join(',')).join('\r\n');
        const url = URL.createObjectURL(new Blob(['\uFEFF', csv], {type: 'text/csv;charset=utf-8'}));
        const link = document.createElement('a');
        link.href = url;
        link.download = 'sales-abc-xyz-matrix.csv';
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
    };

    const audit = find('matrix-audit');
    const dimension = find('audit-dimension');
    const path = new Map();
    let auditRequest, applied;

    async function breakdown() {
        auditRequest?.abort();
        const controller = new AbortController();
        auditRequest = controller;
        const field = dimension.value;
        const params = new URLSearchParams(applied);
        params.set('field', field);
        for (const [key, item] of path) params.set('by_' + key, item.id ?? '');
        const table = find('audit-table');
        table.replaceChildren();
        find('audit-path').textContent = Array.from(path.values(), item => item.label).join(' → ');
        const message = find('audit-message');
        message.textContent = 'Loading stock discrepancies…';
        try {
            const result = await get(root.dataset.discrepancies, params, controller.signal);
            if (controller.signal.aborted) return;
            const rows = result.rows;
            const date = result.oldest?.slice(0, 10) || 'unknown';
            message.textContent = rows.length
                ? `Oldest stock update ${date} · ${knownSum(rows, 'discrepancies')} records · ${knownSum(rows, 'missing_pcs')} unvalued pcs · ${knownSum(rows, 'missing_kg')} unvalued kg`
                : result.warning || 'No discrepancies found.';
            if (!rows.length) return;
            const header = append(append(table, 'thead'), 'tr');
            for (const title of [dimension.selectedOptions[0].text, 'Affected rows', 'Unvalued pcs', 'Unvalued kg',
                'Recorded ₹', 'Coverage %']) append(header, 'th', title);
            const body = append(table, 'tbody');
            for (const row of rows) {
                const tr = append(body, 'tr');
                const td = append(tr, 'td');
                const next = Array.from(dimension.options).find(option => !option.disabled && option.value !== field);
                if (next) {
                    append(td, 'button', row.label).onclick = () => {
                        path.set(field, row);
                        dimension.selectedOptions[0].disabled = true;
                        dimension.value = next.value;
                        breakdown();
                    };
                } else td.textContent = row.label;
                for (const key of ['discrepancies', 'missing_pcs', 'missing_kg', 'recorded', 'coverage']) {
                    append(tr, 'td', number(row[key]));
                }
            }
        } catch (error) {
            if (!controller.signal.aborted) message.textContent = error.message;
        }
    }

    function resetAudit() {
        path.clear();
        for (const option of dimension.options) option.disabled = false;
        dimension.selectedIndex = 0;
        if (audit.open) breakdown();
    }
    audit.ontoggle = () => { if (audit.open) breakdown(); };
    dimension.onchange = breakdown;
    find('audit-reset').onclick = resetAudit;

    async function load(refresh = false) {
        request?.abort();
        const controller = new AbortController();
        request = controller;
        const params = new URLSearchParams(new FormData(form));
        applied = params;
        resetAudit();
        if (refresh) params.set('refresh', '1');
        find('matrix-download').disabled = true;
        find('mx-period').textContent = 'FY to date · XYZ uses completed months · '
            + form.elements.basis.selectedOptions[0].text + ' · ' + form.elements.depth.selectedOptions[0].text;
        status.textContent = 'Loading sales data…';
        find('matrix-results').hidden = true;
        try {
            data = await get(root.dataset.api, params, controller.signal);
            root.querySelector('.mx-fy strong').textContent = [data.start, data.end].map(day =>
                new Date(day + 'T00:00:00').toLocaleDateString('en-GB', {day: 'numeric', month: 'short', year: 'numeric'})
            ).join(' – ');
            selected = '';
            page = 0;
            sortColumn = 2;
            direction = -1;
            const coverage = find('matrix-coverage');
            coverage.replaceChildren();
            for (const month of data.coverage) {
                append(coverage, 'li', `${month.month} · ${number(month.invoices)} invoice rows · ${number(month.invalid_qty)} invalid quantities`);
            }
            const history = data.partial ? data.coverage.slice(0, -1) : data.coverage;
            const missing = history.filter(month => !month.observed).map(month => month.month);
            status.textContent = missing.length ? 'XYZ coverage check failed for ' + missing.join(', ') :
                history.length < 2 ? 'XYZ requires at least two complete months.' : '';
            renderInventory();
            renderGrid();
            renderDetails();
            find('matrix-download').disabled = false;
            find('matrix-results').hidden = false;
        } catch (error) {
            if (!controller.signal.aborted) status.textContent = error.message;
        }
    }

    for (const filter of form.querySelectorAll('[data-filter]')) {
        let loadedPeriod, loading;
        filter.addEventListener('focus', async () => {
            const params = new URLSearchParams(new FormData(form));
            const period = find('matrix-filters').querySelector('.mx-fy').textContent;
            if (loadedPeriod === period || loading) return;
            loading = true;
            params.set('field', filter.name);
            try {
                const previous = new Set(Array.from(filter.selectedOptions, option => option.value));
                const options = await get(root.dataset.options, params);
                filter.replaceChildren();
                for (const option of options) filter.add(new Option(option.label, option.value, false, previous.has(option.value)));
                if (!options.length) append(filter, 'option', 'No values').disabled = true;
                loadedPeriod = period;
            } catch (error) {
                find('mx-feedback').textContent = error.message;
            } finally {
                loading = false;
            }
        });
    }
    const drawer = find('mx-drawer');
    find('mx-open').onclick = () => drawer.showModal();
    find('mx-close').onclick = () => drawer.close();
    form.addEventListener('invalid', event => {
        if (drawer.contains(event.target) && !drawer.open) drawer.showModal();
    }, true);
    form.onsubmit = event => {
        event.preventDefault();
        drawer.close();
        load(event.submitter?.name === 'refresh');
    };
    find('mx-all').onclick = () => select('');
    find('mx-view').onchange = () => {
        sortColumn = 2;
        direction = -1;
        page = 0;
        renderDetails();
    };
    stockFilter.onchange = () => { page = 0; renderDetails(); };
    find('matrix-nonmoving').onclick = () => select('Non-moving');
    color.onchange = renderGrid;
    search.oninput = () => { page = 0; renderDetails(); };
    find('matrix-unclassified').onclick = () => select('Unclassified');
    find('matrix-prev').onclick = () => { page--; renderDetails(); };
    find('matrix-next').onclick = () => { page++; renderDetails(); };
    load();
})();
