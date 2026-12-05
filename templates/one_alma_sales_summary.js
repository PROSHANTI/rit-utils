(() => {
    'use strict';

    const groups = [
        ['clinic', 'Клиника'],
        ['group-one', 'Группа 1'],
        ['first-name', 'По именам'],
        ['surname', 'По фамилиям'],
    ];
    const integerFormat = new Intl.NumberFormat('ru-RU');
    const formatMoney = cents => {
        if (cents === null) return 'Нет цены';
        const rubles = integerFormat.format(cents / 100n);
        return `${rubles},${String(cents % 100n).padStart(2, '0')} ₽`;
    };
    const number = value => integerFormat.format(value);
    const saleAmount = sale => sale.unitCents === null ? null : BigInt(sale.unitCents) * BigInt(sale.quantity);

    function summarizeSales(sales) {
        const totals = {count: sales.length, units: 0, gross: 0n, paid: 0n, debt: 0n, unpriced: 0};
        for (const sale of sales) {
            totals.units += sale.quantity;
            const amount = saleAmount(sale);
            if (amount === null) {
                totals.unpriced++;
                continue;
            }
            totals.gross += amount;
            totals[sale.paid ? 'paid' : 'debt'] += amount;
        }
        return totals;
    }

    function filterSales(sales, group, status) {
        return sales.filter(sale => sale.group === group && (status === 'all' || sale.paid === (status === 'paid')));
    }

    function paymentShare(totals) {
        return totals.gross ? Number((totals.paid * 100n + totals.gross / 2n) / totals.gross) : 0;
    }

    function element(tag, value = null, className = '') {
        const node = document.createElement(tag);
        if (value !== null) node.textContent = value;
        if (className) node.className = className;
        return node;
    }

    function option(value, label) {
        const node = element('option', label);
        node.value = value;
        return node;
    }

    function summaryCards(totals) {
        const cards = element('dl', null, 'summary-cards');
        const metrics = [
            ['Всего начислено', formatMoney(totals.gross), ''],
            ['Оплачено', formatMoney(totals.paid), 'summary-paid'],
            ['Остаток долга', formatMoney(totals.debt), 'summary-debt'],
            ['Продано товаров', `${number(totals.units)} шт.`, ''],
        ];
        for (const [label, value, style] of metrics) {
            const card = element('div', null, 'summary-card');
            card.append(element('dt', label), element('dd', value, style));
            cards.append(card);
        }
        return cards;
    }

    function summaryChart(groupTotals, totals) {
        const charts = element('div', null, 'summary-charts');
        const chart = element('section', null, 'summary-bars');
        const heading = element('div', null, 'summary-chart-heading');
        const legend = element('div', null, 'summary-legend');
        legend.append(element('span', 'Оплачено', 'summary-paid'), element('span', 'Остаток долга', 'summary-debt'));
        heading.append(element('h3', 'Оплата по группам'), legend);
        chart.append(heading);
        const max = groupTotals.reduce((cap, {gross}) => gross > cap ? gross : cap, 1n);
        for (const entry of groupTotals) {
            const row = element('div', null, 'summary-bar-row');
            row.setAttribute('role', 'img');
            row.setAttribute('aria-label', `${entry.label}. Оплачено ${formatMoney(entry.paid)}, долг ${formatMoney(entry.debt)}.`);
            const bar = element('div', null, 'summary-bar');
            for (const key of ['paid', 'debt']) {
                const part = element('span', null, `summary-${key}`);
                part.style.width = `${100 * Number(entry[key]) / Number(max)}%`;
                bar.append(part);
            }
            row.append(element('span', entry.label), bar, element('span', formatMoney(entry.gross), 'summary-number'));
            chart.append(row);
        }
        const share = paymentShare(totals);
        const rate = element('div', null, 'summary-rate');
        const donut = element('strong', `${share}%`);
        donut.style.setProperty('--payment-share', `${share}%`);
        rate.append(donut, element('span', 'Доля оплаты'));
        charts.append(chart, rate);
        return charts;
    }

    function table(label, columns) {
        const wrapper = element('div', null, 'inventory-scroll summary-scroll');
        wrapper.tabIndex = 0;
        wrapper.setAttribute('aria-label', label);
        const result = element('table', null, 'summary-table');
        result.append(element('caption', label, 'visually-hidden'));
        const header = result.createTHead().insertRow();
        for (const [heading, style] of columns) {
            const th = element('th', heading, style);
            th.scope = 'col';
            header.append(th);
        }
        wrapper.append(result);
        return {wrapper, table: result, body: result.createTBody()};
    }

    function addTotals(row, totals) {
        const moneyColumns = [
            [number(totals.count), ''], [number(totals.units), ''], [formatMoney(totals.gross), ''],
            [formatMoney(totals.paid), ' summary-paid'], [formatMoney(totals.debt), ' summary-debt'], [`${paymentShare(totals)}%`, ''],
        ];
        for (const [value, style] of moneyColumns) row.append(element('td', value, `summary-number${style}`));
    }

    function displayBuyer(sale) {
        return sale.buyer?.trim() || 'Без покупателя';
    }

    function buyerBalances(sales) {
        const balances = new Map();
        for (const sale of sales) {
            const label = displayBuyer(sale);
            const key = label.normalize('NFKC').toLocaleLowerCase('ru').replace(/ё/g, 'е').replace(/\s+/g, ' ');
            const entry = balances.get(key) || {label, debt: 0n};
            if (!sale.paid) entry.debt += saleAmount(sale) ?? 0n;
            balances.set(key, entry);
        }
        const sortNames = new Intl.Collator('ru');
        return [...balances.values()]
            .filter(({debt}) => debt > 0n)
            .sort((a, b) => a.debt === b.debt
                ? sortNames.compare(a.label, b.label)
                : a.debt > b.debt ? -1 : 1);
    }

    class SalesSummary {
        constructor({opener, dialog, api, csrfToken, errorMessage}) {
            Object.assign(this, {opener, dialog, api, csrfToken, errorMessage});
            this.content = dialog.querySelector('#sales-summary-content');
            this.message = dialog.querySelector('#sales-summary-message');
            this.retry = dialog.querySelector('[data-summary-retry]');
            this.closeButton = dialog.querySelector('[data-summary-close]');
            this.tabs = Array.from(dialog.querySelectorAll('[role="tab"]'));
            this.group = 'overview';
            this.filters = new Map();
            this.sales = null;
            this.readSequence = 0;
            this.saving = false;
            opener.addEventListener('click', () => {
                if (dialog.open) return;
                dialog.showModal();
                this.sales = null;
                this.selectTab(this.tabs[0]);
                this.load();
            });
            this.retry.addEventListener('click', () => this.load());
            this.closeButton.addEventListener('click', () => {
                if (!this.saving) dialog.close();
            });
            dialog.addEventListener('cancel', event => {
                if (this.saving) event.preventDefault();
            });
            for (const tab of this.tabs) {
                tab.addEventListener('click', () => this.selectTab(tab));
                tab.addEventListener('keydown', event => this.moveTab(event, tab));
            }
        }

        setMessage(text, error = false) {
            this.message.textContent = text;
            this.message.classList.toggle('error', error);
        }

        async load() {
            const sequence = ++this.readSequence;
            const stillOpen = () => this.dialog.open && sequence === this.readSequence;
            this.setMessage('Загружаю продажи…');
            this.retry.hidden = true;
            this.content.setAttribute('aria-busy', 'true');
            try {
                const data = await this.api('/one_alma/sales/summary', {method: 'GET', cache: 'no-store'});
                if (!stillOpen()) return;
                this.sales = data.sales;
                this.render();
                this.setMessage('');
            } catch (error) {
                if (!stillOpen()) return;
                this.setMessage(this.errorMessage(error), true);
                this.retry.hidden = false;
            } finally {
                if (stillOpen()) this.content.removeAttribute('aria-busy');
            }
        }

        selectTab(tab) {
            this.group = tab.dataset.group;
            for (const current of this.tabs) {
                current.tabIndex = current === tab ? 0 : -1;
                current.setAttribute('aria-selected', String(current === tab));
            }
            this.content.setAttribute('aria-labelledby', tab.id);
            this.render();
            tab.focus();
        }

        moveTab(event, tab) {
            const index = this.tabs.indexOf(tab);
            const next = {
                ArrowLeft: (index + this.tabs.length - 1) % this.tabs.length,
                ArrowRight: (index + 1) % this.tabs.length,
                Home: 0,
                End: this.tabs.length - 1,
            }[event.key];
            if (next === undefined) return;
            event.preventDefault();
            this.selectTab(this.tabs[next]);
        }

        render() {
            this.content.replaceChildren();
            if (this.sales === null) return;
            const overview = this.group === 'overview';
            const sales = overview ? this.sales : filterSales(this.sales, this.group, 'all');
            const totals = summarizeSales(sales);
            this.content.append(summaryCards(totals));
            if (totals.unpriced) {
                this.content.append(element('p',
                    `Денежные итоги по ${number(totals.count - totals.unpriced)} из ${number(totals.count)} продаж с указанной ценой.`,
                    'summary-note'));
            }
            if (overview) this.renderOverview(totals);
            else this.renderDetails(sales);
        }

        renderOverview(totals) {
            const groupTotals = groups.map(([group, label]) => ({
                id: group, label, ...summarizeSales(filterSales(this.sales, group, 'all')),
            }));
            this.content.append(summaryChart(groupTotals, totals));
            const headings = ['Продаж', 'Товаров, шт.', 'Начислено', 'Оплачено', 'Долг', 'Оплата, %'];
            const summary = table('Итоги по группам', [['Группа', ''], ...headings.map(label => [label, 'summary-number'])]);
            for (const group of groupTotals) {
                const row = summary.body.insertRow();
                const button = element('button', group.label, 'summary-group-link');
                button.type = 'button';
                button.addEventListener('click', () => this.selectTab(this.tabs.find(tab => tab.dataset.group === group.id)));
                row.insertCell().append(button);
                addTotals(row, group);
            }
            const totalRow = summary.table.createTFoot().insertRow();
            const totalHeading = element('th', 'Итого');
            totalHeading.scope = 'row';
            totalRow.append(totalHeading);
            addTotals(totalRow, totals);
            this.content.append(summary.wrapper);
        }

        renderDetails(sales) {
            const status = this.filters.get(this.group) || 'all';
            const visible = filterSales(sales, this.group, status);
            const group = this.group;
            const named = group === 'first-name' || group === 'surname';
            const toolbar = element('div', null, 'summary-toolbar');
            const label = element('label', 'Статус');
            const select = element('select');
            select.id = 'summary-filter';
            select.append(option('all', 'Все продажи'), option('unpaid', 'Не оплачено'), option('paid', 'Оплачено'));
            select.value = status;
            select.addEventListener('change', () => {
                this.filters.set(group, select.value);
                this.render();
                this.content.querySelector('#summary-filter').focus();
            });
            label.append(select);
            toolbar.append(element('p', `Показано ${number(visible.length)} из ${number(sales.length)} продаж`), label);
            this.content.append(toolbar);
            if (named) this.renderBuyerBalances(sales);

            const columns = [['№', 'summary-number'], ['Дата', '']];
            if (named) columns.push(['Покупатель', '']);
            columns.push(['Товар', ''], ['Кол-во', 'summary-number'], ['Цена за шт.', 'summary-number'],
                ['Сумма', 'summary-number'], ['Статус оплаты', '']);
            const details = table('Продажи в группе', columns);
            for (const sale of visible) this.renderSaleRow(details.body.insertRow(), sale, named);
            if (!visible.length) {
                const cell = details.body.insertRow().insertCell();
                cell.colSpan = columns.length;
                cell.className = 'summary-empty';
                cell.textContent = sales.length ? 'Продаж с таким статусом пока нет' : 'Продаж в этой группе пока нет';
            }
            this.content.append(details.wrapper);
        }

        renderBuyerBalances(sales) {
            const balances = buyerBalances(sales);
            if (!balances.length) return;
            const breakdown = element('details', null, 'summary-breakdown');
            const list = element('ul');
            for (const {label, debt} of balances) {
                const item = element('li');
                item.append(element('span', label), element('strong', formatMoney(debt), 'summary-debt'));
                list.append(item);
            }
            breakdown.append(element('summary', 'Остаток по покупателям'), list);
            this.content.append(breakdown);
        }

        renderSaleRow(row, sale, named) {
            const cell = (value, style = '') => row.append(element('td', value, style));
            cell(number(sale.number), 'summary-number');
            const date = element('time', sale.date.split('-').reverse().join('.'));
            date.dateTime = sale.date;
            row.insertCell().append(date);
            if (named) cell(displayBuyer(sale), 'summary-buyer');
            cell(sale.product, 'summary-product');
            cell(number(sale.quantity), 'summary-number');
            cell(formatMoney(sale.unitCents === null ? null : BigInt(sale.unitCents)), 'summary-number');
            cell(formatMoney(saleAmount(sale)), 'summary-number');

            const select = element('select', null, 'summary-payment');
            select.setAttribute('aria-label', `Оплата продажи №${sale.number}`);
            select.dataset.saleId = String(sale.id);
            select.dataset.paid = String(sale.paid);
            select.append(option('false', 'Не оплачено'), option('true', 'Оплачено'));
            select.value = String(sale.paid);
            select.disabled = this.saving;
            select.addEventListener('change', () => this.setPaid(sale, select.value === 'true'));
            row.insertCell().append(select);
        }

        async setPaid(sale, paid) {
            if (this.saving || sale.paid === paid) return;

            const group = this.group;
            const filter = this.filters.get(group);
            const breakdownOpen = this.content.querySelector('.summary-breakdown')?.open;
            this.saving = true;
            this.closeButton.disabled = true;
            this.content.querySelectorAll('.summary-payment').forEach(select => { select.disabled = true; });
            this.setMessage('Сохраняю статус оплаты…');
            const body = new FormData();
            body.set('csrf_token', this.csrfToken);
            body.set('paid', String(paid));
            try {
                const result = await this.api(`/one_alma/sales/${sale.id}/payment`, {method: 'POST', body});
                sale.paid = result.paid;
                this.setMessage(`Продажа №${sale.number}. ${sale.paid ? 'Оплачено' : 'Не оплачено'}.`);
            } catch (error) {
                this.setMessage(this.errorMessage(error), true);
            } finally {
                this.saving = false;
                this.closeButton.disabled = false;
                this.render();
                if (this.group === group && this.filters.get(group) === filter) {
                    const breakdown = this.content.querySelector('.summary-breakdown');
                    if (breakdown) breakdown.open = Boolean(breakdownOpen);
                    const controls = Array.from(this.content.querySelectorAll('.summary-payment'));
                    const previous = controls.find(select => select.dataset.saleId === String(sale.id));
                    (previous || this.content.querySelector('#summary-filter'))?.focus();
                }
            }
        }
    }

    const exports = {
        mount(config) {
            if (config.opener && config.dialog) return new SalesSummary(config);
        },
        summarizeSales, filterSales, formatMoney,
    };
    if (typeof module !== 'undefined' && module.exports) module.exports = exports;
    else window.OneAlmaSalesSummary = exports;
})();
