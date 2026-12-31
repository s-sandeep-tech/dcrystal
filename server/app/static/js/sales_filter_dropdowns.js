window.salesFilterDropdowns = function(fields) {
    const filterDropdowns = new Map();
    function element(tag, text, className) {
        const el = document.createElement(tag);
        if (text != null) el.textContent = text;
        if (className) el.className = className;
        return el;
    }
    function buildFilterDropdown(select) {
        const label = select.getAttribute('aria-label');
        const allText = `All ${label === 'Purity' ? 'purities' : ['Sales staff','Manager informed'].includes(label) ? label.toLowerCase() : label.toLowerCase() + 's'}`;
        const details = element('details', null, 'sales-multiselect');
        const summary = element('summary'); summary.setAttribute('aria-labelledby', `filter-label-${select.name} filter-value-${select.name}`);
        const value = element('span', allText); value.id = `filter-value-${select.name}`;
        const icon = element('span', 'expand_more', 'material-symbols-outlined'); icon.setAttribute('aria-hidden', 'true');
        summary.append(value, icon);
        const panel = element('div', null, 'sales-multiselect-panel');
        const search = element('input'); search.type = 'search'; search.placeholder = `Search ${label.toLowerCase()}…`; search.setAttribute('aria-label', `Search ${label.toLowerCase()}`);
        const tools = element('div', null, 'sales-multiselect-tools');
        const count = element('span'); count.setAttribute('aria-live', 'polite');
        const clear = element('button', 'Clear'); clear.type = 'button'; clear.setAttribute('aria-label', `Clear ${label.toLowerCase()}`); tools.append(count, clear);
        const list = element('div', null, 'sales-multiselect-options'); list.setAttribute('role', 'group'); list.setAttribute('aria-label', `${label} options`);
        panel.append(search, tools, list); details.append(summary, panel); select.after(details);
        function updateSummary() {
            const chosen = [...select.selectedOptions];
            value.textContent = chosen.length === 0 ? allText : chosen.length === 1 ? chosen[0].text : `${chosen.length} selected`;
            summary.title = chosen.map(option => option.text).join(', ') || allText;
            details.classList.toggle('has-selection', chosen.length > 0); clear.disabled = !chosen.length;
        }
        function refresh() {
            updateSummary(); list.replaceChildren();
            const query = search.value.trim().toLocaleLowerCase();
            const matches = [...select.options].filter(option => !option.disabled && option.text.toLocaleLowerCase().includes(query));
            count.textContent = `${matches.length} options · ${select.selectedOptions.length} selected`;
            if (!matches.length) list.append(element('p', 'No matching options', 'sales-multiselect-empty'));
            for (const option of matches) {
                const row = element('label'); const checkbox = element('input'); checkbox.type = 'checkbox'; checkbox.checked = option.selected;
                checkbox.addEventListener('change', () => { option.selected = checkbox.checked; updateSummary(); count.textContent = `${matches.length} options · ${select.selectedOptions.length} selected`; });
                row.append(checkbox, element('span', option.text)); list.append(row);
            }
        }
        details.addEventListener('toggle', () => {
            if (details.open) {
                filterDropdowns.forEach(dropdown => { if (dropdown.details !== details) dropdown.details.open = false; });
                search.focus();
            }
        });
        search.addEventListener('input', refresh);
        search.addEventListener('keydown', event => { if (event.key === 'Enter') event.preventDefault(); });
        details.addEventListener('keydown', event => { if (event.key === 'Escape') { event.preventDefault(); details.open = false; summary.focus(); } });
        clear.addEventListener('click', () => { [...select.options].forEach(option => { option.selected = false; }); refresh(); });
        filterDropdowns.set(select, { details, refresh, reset() { search.value = ''; details.open = false; refresh(); } });
        refresh();
    }
    document.addEventListener('click', event => filterDropdowns.forEach(dropdown => {
        if (!dropdown.details.contains(event.target)) dropdown.details.open = false;
    }));
    fields.forEach(buildFilterDropdown);
    return filterDropdowns;
};
