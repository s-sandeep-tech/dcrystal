const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../app/static/js/report_menu_settings.js'), 'utf8');

async function loadFailure(response) {
    const elements = Object.fromEntries(['status', 'retry', 'controls'].map(name => [`rc-${name}`, {style: {}}]));
    const context = {
        window: {},
        document: {getElementById: id => elements[id], addEventListener() {}},
        localStorage: {getItem: () => 'test-token'},
        fetch: async () => response,
    };
    vm.runInNewContext(source, context);
    await context.window.loadReportMenuSettings();
    return elements;
}

test('HTML server errors show an actionable message and allow retry', async () => {
    const elements = await loadFailure({status: 500, ok: false, json: async () => {throw new SyntaxError('Unexpected token <');}});
    assert.match(elements['rc-status'].textContent, /Unable to load.*HTTP 500.*database migration/);
    assert.equal(elements['rc-retry'].hidden, false);
    assert.equal(elements['rc-controls'].disabled, true);
});

test('JSON API errors preserve the server message', async () => {
    const elements = await loadFailure({status: 403, ok: false, json: async () => ({msg: 'Access denied'})});
    assert.equal(elements['rc-status'].textContent, 'Access denied');
    assert.equal(elements['rc-retry'].hidden, false);
});
