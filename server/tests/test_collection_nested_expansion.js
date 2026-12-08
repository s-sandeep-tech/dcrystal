// Run with: node server/tests/test_collection_nested_expansion.js
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const handlers = [];
const requests = [];
const document = {
    addEventListener(type, handler) { if (type === 'click') handlers.push(handler); },
    querySelector() { return null; }
};
const context = vm.createContext({
    document, window: {}, URLSearchParams, AbortController,
    localStorage: { getItem() { return 'test-token'; } },
    console: { error() {} },
    fetch(url, options) {
        return new Promise(resolve => requests.push({ url, options, resolve }));
    }
});
vm.runInContext(fs.readFileSync(path.join(__dirname,
    '../app/static/js/collection_wise_average_delivery_days.js'), 'utf8'), context);
vm.runInContext(`collectFilterValues = () => {};
    filterValues.location = 'Branch A,Branch B';
    initCollectionGrouping(); initLocationBarcodeGrouping();`, context);

function location(branch) {
    const content = { dataset: {}, innerHTML: '' };
    let expanded = 'false';
    const toggle = {
        dataset: { barcodeGroupKey: JSON.stringify({ collection: 'Collection',
            master_collection: 'Master', location: branch }) },
        disabled: false,
        getAttribute() { return expanded; },
        setAttribute(name, value) { expanded = value; },
        querySelector() { return null; },
        closest() { return summary; }
    };
    const detail = { querySelector() { return content; }, classList: { toggle() {} } };
    const summary = { nextElementSibling: detail, querySelector() { return toggle; } };
    detail.previousElementSibling = summary;
    return { content, toggle, summary, detail,
        target: { closest(selector) { return selector === '[data-location-summary-row]' ? summary : null; } },
        pageTarget(page) {
            return {
                dataset: { locationBarcodePage: String(page) }, disabled: false,
                closest(selector) {
                    if (selector === '[data-location-barcode-page]') return this;
                    if (selector === '[data-location-barcode-row]') return detail;
                    return null;
                }
            };
        }
    };
}
function click(target) { handlers.forEach(handler => handler({ target })); }
async function complete(request, html = '<table>barcodes</table>', ok = true) {
    request.resolve({ ok, status: ok ? 200 : 500, text: async () => html });
    await new Promise(resolve => setImmediate(resolve));
}

(async () => {
    const first = location('Branch A');
    const second = location('Branch B');
    click(first.target);
    click(second.target);
    assert.equal(requests.length, 2);
    const params = new URL(requests[0].url, 'http://local').searchParams;
    assert.equal(JSON.parse(params.get('group_key')).location, 'Branch A');
    assert.equal(params.get('location'), 'Branch A,Branch B');
    assert.equal(params.get('barcode_page'), '1');
    assert.equal(params.get('barcode_per_page'), '25');
    assert.equal(params.has('detail_page'), false);
    assert.equal(requests[0].options.headers.Authorization, 'Bearer test-token');
    await complete(requests[0], 'First location');
    await complete(requests[1], 'Second location');
    assert.equal(first.content.innerHTML, 'First location');
    assert.equal(second.content.innerHTML, 'Second location');

    // Collapse/reopen reuses loaded details without touching the other location.
    click(first.target);
    assert.equal(first.toggle.getAttribute(), 'false');
    click(first.target);
    assert.equal(requests.length, 2);
    assert.equal(second.toggle.getAttribute(), 'true');

    click(first.pageTarget(2));
    assert.equal(new URL(requests[2].url, 'http://local').searchParams.get('barcode_page'), '2');
    await complete(requests[2], 'First page two');
    assert.equal(first.content.dataset.page, '2');
    assert.equal(second.content.innerHTML, 'Second location');

    // A parent location-page change cancels only its own barcode requests.
    const old = context.loadLocationBarcodes(first.toggle, 3);
    const other = context.loadLocationBarcodes(second.toggle, 2);
    context.abortLocationBarcodeRequests({ contains(toggle) { return toggle === first.toggle; } });
    assert.equal(requests[3].options.signal.aborted, true);
    assert.equal(requests[4].options.signal.aborted, false);
    await complete(requests[3], 'Stale barcode content');
    await complete(requests[4], 'Second page two');
    await Promise.all([old, other]);
    assert.notEqual(first.content.innerHTML, 'Stale barcode content');
    assert.equal(second.content.innerHTML, 'Second page two');

    const pending = context.loadLocationBarcodes(second.toggle, 3);
    context.abortCollectionDetailRequests();
    assert.equal(requests[5].options.signal.aborted, true);
    await complete(requests[5], 'Stale after filter refresh');
    await pending;
    assert.notEqual(second.content.innerHTML, 'Stale after filter refresh');

    const failed = context.loadLocationBarcodes(first.toggle, 4);
    await complete(requests[6], 'Server error', false);
    await failed;
    assert.equal(first.toggle.disabled, false);
    assert.match(first.content.innerHTML, /data-location-barcode-page="4"/);
    click(first.pageTarget(4));
    await complete(requests[7], 'Retry succeeded');
    assert.equal(first.content.innerHTML, 'Retry succeeded');
    console.log('Nested expansion checks passed: location isolation, paging, caching, cancellation, retry.');
})().catch(error => { console.error(error); process.exitCode = 1; });
