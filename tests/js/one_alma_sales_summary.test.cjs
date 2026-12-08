const assert = require('node:assert/strict');
const {test} = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {summarizeSales, filterSales, formatMoney} = require('../../templates/one_alma_sales_summary.js');

class Element {
    constructor(tag = 'div') {
        this.tagName = tag;
        this.children = [];
        this.attributes = new Map();
        this.listeners = new Map();
        this.dataset = {};
        this.styles = new Map();
        this.style = {setProperty: (key, value) => this.styles.set(key, value)};
        this.classList = {toggle() {}};
    }
    get textContent() { return [this.text || '', ...this.children.map(child => child.textContent)].join(' '); }
    set textContent(value) { this.text = String(value); this.children = []; }
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this.children = children; }
    createTHead() { return this.addElement('thead'); }
    createTBody() { return this.addElement('tbody'); }
    createTFoot() { return this.addElement('tfoot'); }
    insertRow() { return this.addElement('tr'); }
    insertCell() { return this.addElement('td'); }
    addElement(tag) { const child = new Element(tag); this.append(child); return child; }
    setAttribute(key, value) { this.attributes.set(key, value); }
    removeAttribute(key) { this.attributes.delete(key); }
    addEventListener(name, callback) { this.listeners.set(name, callback); }
    emit(name) { return this.listeners.get(name)?.({target: this}); }
    focus() { this.focused = true; }
    showModal() { this.open = true; }
    close() { this.open = false; }

    matches(selector) {
        if (selector.startsWith('#')) return this.id === selector.slice(1);
        if (selector.startsWith('.')) return this.className?.split(' ').includes(selector.slice(1));
        if (selector === '[role="tab"]') return this.attributes.get('role') === 'tab';
        return this.attributes.has(selector.slice(1, -1));
    }

    querySelectorAll(selector) {
        return this.children.flatMap(child => [
            ...(child.matches(selector) ? [child] : []),
            ...child.querySelectorAll(selector),
        ]);
    }

    querySelector(selector) { return this.querySelectorAll(selector)[0]; }
}

const sale = {
    id: 45, number: 2, group: 'first-name', unitCents: 8025, quantity: 2, paid: false,
    date: '2026-12-05', buyer: '<Анна>', product: '<img src=x onerror=alert(1)>',
};

function setup(responses) {
    const source = fs.readFileSync(path.join(__dirname, '../../templates/one_alma_sales_summary.js'), 'utf8');
    const window = {};
    vm.runInNewContext(source, {window, FormData, Intl, document: {createElement: tag => new Element(tag)}});
    const opener = new Element('button');
    const dialog = new Element('dialog');
    const results = new Element();
    results.id = 'sales-summary-content';
    const message = new Element('p');
    message.id = 'sales-summary-message';
    const close = new Element('button');
    close.setAttribute('data-summary-close', '');
    const retry = new Element('button');
    retry.setAttribute('data-summary-retry', '');
    const tabs = {};
    for (const group of ['overview', 'clinic', 'group-one', 'first-name', 'surname']) {
        const tab = new Element('button');
        tab.id = `summary-${group}`;
        tab.setAttribute('role', 'tab');
        tab.dataset.group = group;
        tabs[group] = tab;
    }
    dialog.append(...Object.values(tabs), results, message, close, retry);
    const calls = [];
    window.OneAlmaSalesSummary.mount({
        dialog, opener, csrfToken: 'test-csrf', errorMessage: error => error.message,
        async api(url, options) {
            calls.push({url, options});
            assert.ok(responses.length, `Unexpected request for ${url}`);
            const response = responses.shift();
            if (response instanceof Error) throw response;
            return response;
        },
    });
    return {opener, results, close, tabs, message, calls};
}

const complete = () => new Promise(setImmediate);

test('money is counted in integer kopecks, including zero and sales without price', () => {
    const paid = {...sale, unitCents: 0, quantity: 3, paid: true};
    const unpriced = {...sale, unitCents: null, quantity: 4, paid: true};

    const totals = summarizeSales([sale, paid, unpriced]);

    assert.deepEqual(totals, {count: 3, units: 9, gross: 16050n, paid: 0n, debt: 16050n, unpriced: 1});
    assert.equal(formatMoney(totals.gross), '160,50 ₽');
    assert.equal(formatMoney(null), 'Нет цены');
    assert.deepEqual(filterSales([sale, paid, unpriced], 'first-name', 'paid'), [paid, unpriced]);
});

test('status changes by stable sale ID, uses CSRF, updates the totals and preserves plain product text', async () => {
    const ui = setup([{sales: [{...sale}]}, {paid: true}]);

    ui.opener.emit('click');
    await complete();
    ui.tabs['first-name'].emit('click');
    const status = ui.results.querySelector('.summary-payment');
    assert.equal(status.value, 'false');
    assert.ok(ui.results.textContent.includes('<img src=x onerror=alert(1)>'));
    assert.equal(ui.results.querySelectorAll('.summary-product').length, 1);
    assert.ok(ui.results.querySelector('.summary-breakdown'));
    status.value = 'true';
    await status.emit('change');

    assert.equal(ui.calls[1].url, '/one_alma/sales/45/payment');
    assert.equal(ui.calls[1].options.method, 'POST');
    assert.equal(ui.calls[1].options.body.get('csrf_token'), 'test-csrf');
    assert.equal(ui.calls[1].options.body.get('paid'), 'true');
    assert.equal(ui.results.querySelector('.summary-payment').value, 'true');
    assert.equal(ui.results.querySelector('.summary-breakdown'), undefined);
    assert.deepEqual(ui.results.querySelectorAll('.summary-card').map(card => card.children[1].textContent),
        ['160,50 ₽', '160,50 ₽', '0,00 ₽', '2 шт.']);
});

test('buyer balances show only positive debt and combine different cases of the same name', async () => {
    const sales = [
        {...sale, buyer: 'Анна'},
        {...sale, id: 46, number: 3, buyer: 'АННА', unitCents: 500, quantity: 1},
        {...sale, id: 47, number: 4, buyer: 'Анна', paid: true},
        {...sale, id: 48, number: 5, buyer: 'Ольга', paid: true},
        {...sale, id: 49, number: 6, buyer: 'Мария', unitCents: 0},
        {...sale, id: 50, number: 7, buyer: 'Елена', unitCents: null},
    ];
    const ui = setup([{sales}]);

    ui.opener.emit('click');
    await complete();
    ui.tabs['first-name'].emit('click');

    const balances = ui.results.querySelector('.summary-breakdown').children[1].children;
    assert.deepEqual(balances.map(row => row.children.map(cell => cell.textContent)), [['Анна', '165,50 ₽']]);
    assert.equal(ui.results.querySelectorAll('.summary-payment').length, sales.length);
});

test('a failed payment keeps the last confirmed debt, and opening again reloads data', async () => {
    const ui = setup([{sales: [{...sale}]}, new Error('Сохранить статус не удалось.'), {sales: []}]);

    ui.opener.emit('click');
    await complete();
    ui.tabs['first-name'].emit('click');
    const status = ui.results.querySelector('.summary-payment');
    status.value = 'true';
    await status.emit('change');

    assert.equal(ui.results.querySelector('.summary-payment').value, 'false');
    assert.match(ui.message.textContent, /Сохранить статус не удалось/);
    assert.deepEqual(ui.results.querySelectorAll('.summary-card').map(card => card.children[1].textContent.trim()),
        ['160,50 ₽', '0,00 ₽', '160,50 ₽', '2 шт.']);

    ui.close.emit('click');
    ui.opener.emit('click');
    await complete();

    assert.equal(ui.calls[2].url, '/one_alma/sales/summary');
    assert.equal(ui.calls[2].options.cache, 'no-store');
    assert.equal(ui.results.querySelectorAll('.summary-card').at(-1).children[1].textContent.trim(), '0 шт.');
});

test('a late read from a previous opening cannot replace a fresher sale state', async () => {
    let finishOldRead;
    const stale = new Promise(resolve => { finishOldRead = resolve; });
    const ui = setup([stale, {sales: [{...sale, paid: true}]}]);

    ui.opener.emit('click');
    ui.close.emit('click');
    ui.opener.emit('click');
    await complete();
    finishOldRead({sales: [{...sale, paid: false}]});
    await complete();
    ui.tabs['first-name'].emit('click');

    assert.equal(ui.results.querySelector('.summary-payment').value, 'true');
    assert.equal(ui.results.querySelectorAll('.summary-card')[1].children[1].textContent, '160,50 ₽');
});
