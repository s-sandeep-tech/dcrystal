const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const requests = [];
const elements = new Map();
for (const id of ['stockMovementModal', 'stockMovementSearch', 'stockMovementBranch',
                   'stockMovementContent', 'stockMovementSearchForm', 'stockMovementSummary']) {
    elements.set(id, {
        open: false, value: '', innerHTML: '', textContent: '', handlers: {},
        addEventListener(type, fn) { this.handlers[type] = fn; },
        querySelector() { return null; },
        showModal() { this.open = true; },
        close() { this.open = false; this.handlers.close?.(); }
    });
}
const document = {
    getElementById(id) { return elements.get(id); },
    addEventListener(type, fn) { if (type === 'DOMContentLoaded') fn(); }
};
const context = vm.createContext({
    document, window: { setTimeout, clearTimeout }, URLSearchParams, AbortController,
    appliedStockFilters: { location: 'Allowed', division: 'Gold', purity: '22',
        classification: 'Ring', make: 'Make A', collection: 'Collection A',
        section: 'Ring', prov_type: 'Regular', provision_mode: 'Fixed',
        state: 'KERALA', sort_by: 'in_shop_wt', sort_order: 'desc' },
    localStorage: { getItem() { return 'token'; } },
    fetch(url, options) { return new Promise((resolve, reject) => requests.push({ url, options, resolve, reject })); }
});
vm.runInContext(fs.readFileSync(path.join(__dirname,
    '../app/static/js/location_intransit_movements.js'), 'utf8'), context);
const modal = elements.get('stockMovementModal');
const content = elements.get('stockMovementContent');
const button = id => ({ dataset: { branchId: String(id), location: 'Allowed' } });
const flush = () => new Promise(resolve => setImmediate(resolve));
async function complete(index, html, ok = true) {
    requests[index].resolve({ ok, headers: { get() { return 'text/html'; } }, text: async () => html });
    await flush();
}
function page(number) {
    const target = { dataset: { movementPage: String(number) }, disabled: false };
    modal.handlers.click({ target: { closest(selector) { return selector === '[data-movement-page]' ? target : null; } } });
}
(async () => {
    context.window.openStockMovementModal(button(10));
    assert.equal(modal.open, true);
    let params = new URL(requests[0].url, 'http://local').searchParams;
    assert.equal(params.get('branch_id'), '10');
    assert.equal(params.get('division'), 'Gold');
    assert.equal(params.get('purity'), '22');
    assert.equal(params.get('state'), 'KERALA');
    assert.equal(params.get('prov_type'), 'Regular');
    assert.equal(params.has('sort_by'), false);
    assert.equal(requests[0].options.headers.Authorization, 'Bearer token');
    await complete(0, 'First branch');
    assert.equal(content.innerHTML, 'First branch');

    page(2);
    assert.equal(new URL(requests[1].url, 'http://local').searchParams.get('page'), '2');
    await complete(1, 'Second page');
    elements.get('stockMovementSearch').value = 'ABC';
    elements.get('stockMovementSearchForm').handlers.submit({ preventDefault() {} });
    params = new URL(requests[2].url, 'http://local').searchParams;
    assert.equal(params.get('search'), 'ABC');
    assert.equal(params.get('page'), '1');
    assert.equal(params.get('branch_id'), '10');

    // Opening a different branch cancels the old query and ignores stale HTML.
    context.window.openStockMovementModal(button(20));
    assert.equal(requests[2].options.signal.aborted, true);
    await complete(3, 'New branch');
    await complete(2, 'Stale branch');
    assert.equal(content.innerHTML, 'New branch');
    assert.equal(elements.get('stockMovementSearch').value, '');

    page(2);
    modal.handlers.cancel({ preventDefault() {} });
    assert.equal(requests[4].options.signal.aborted, true);
    assert.equal(modal.open, false);
    await complete(4, 'Stale after close');
    assert.notEqual(content.innerHTML, 'Stale after close');

    context.window.openStockMovementModal(button(10));
    requests[5].reject(new Error('Network unavailable'));
    await flush();
    assert.match(content.innerHTML, /data-movement-retry/);
    modal.handlers.click({ target: { closest(selector) { return selector === '[data-movement-retry]' ? {} : null; } } });
    await complete(6, 'Retry success');
    assert.equal(content.innerHTML, 'Retry success');
    context.window.closeStockMovementModal();
    console.log('Movement modal checks passed: filters, paging, search, cancellation, stale responses, close, retry.');
})().catch(error => { console.error(error); process.exitCode = 1; });
