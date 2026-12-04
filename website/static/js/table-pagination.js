/*
 * Shared table pagination for the admin-side screens.
 *
 * Any data table rendered inside a base layout that includes this file gets
 * 10 rows per page plus Previous / page numbers / Next controls. It is
 * client-side on purpose: the admin list screens already filter and sort rows
 * in the browser, so server-side paging would only page the filtered subset.
 *
 * Rows hidden by an existing filter (inline display:none or the `hidden`
 * class) are skipped, and the pager updates when filters/sort reorder rows.
 */
(function () {
    'use strict';

    if (window.__pgpcTablePaginationLoaded) return;
    window.__pgpcTablePaginationLoaded = true;

    var PAGE_SIZE = 10;
    var states = new WeakMap();
    var stylesInjected = false;

    function injectStyles() {
        if (stylesInjected) return;
        stylesInjected = true;
        var style = document.createElement('style');
        style.id = 'pgpc-pagination-styles';
        style.textContent = [
            '.pg-hide{display:none!important}',
            '.pg-pagination{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:.5rem;',
            'padding:.7rem 1rem;border-top:1px solid #e5e7eb;background:#f9fafb;font-size:.8125rem;color:#4b5563}',
            '.pg-pagination .pg-info{font-size:.75rem;color:#6b7280}',
            '.pg-pagination .pg-buttons{display:flex;align-items:center;gap:.25rem;flex-wrap:wrap}',
            '.pg-pagination button{min-width:2.25rem;padding:.375rem .6rem;border:1px solid #d1d5db;border-radius:.375rem;',
            'background:#fff;color:#374151;font-size:.75rem;font-weight:500;line-height:1.25;cursor:pointer}',
            '.pg-pagination button:hover:not(:disabled){background:#f3f4f6}',
            '.pg-pagination button.pg-active{background:#4f46e5;border-color:#4f46e5;color:#fff}',
            '.pg-pagination button:disabled{opacity:.45;cursor:not-allowed}',
            '.pg-pagination .pg-ellipsis{padding:0 .25rem;color:#9ca3af;font-size:.75rem}',
            '@media print{.pg-pagination{display:none!important}.pg-hide{display:table-row!important}}'
        ].join('');
        document.head.appendChild(style);
    }

    function hasServerPagination() {
        return !!document.querySelector('nav[aria-label="Pages"]');
    }

    function isSkippedTable(table) {
        if (!table || !table.tBodies || !table.tBodies.length) return true;
        if (table.hasAttribute('data-no-pagination')) return true;
        if (table.closest('[data-no-pagination], aside, nav, header')) return true;
        return false;
    }

    function countableRows(tbody) {
        return Array.prototype.filter.call(tbody.rows, function (row) {
            if (row.classList.contains('no-results-message')) return false;
            if (row.hasAttribute('data-pg-ignore')) return false;
            // "No records found" placeholder rows span the whole table.
            if (row.cells.length === 1 && row.cells[0].colSpan > 1) return false;
            return true;
        });
    }

    function isFilteredOut(row) {
        return row.style.display === 'none' || row.classList.contains('hidden');
    }

    function pageNumbers(current, pages) {
        var out = [];
        if (pages <= 7) {
            for (var i = 1; i <= pages; i++) out.push(i);
            return out;
        }
        out.push(1);
        var start = Math.max(2, current - 1);
        var end = Math.min(pages - 1, current + 1);
        if (start > 2) out.push('...');
        for (var p = start; p <= end; p++) out.push(p);
        if (end < pages - 1) out.push('...');
        out.push(pages);
        return out;
    }

    function updatePager(state, total, pages) {
        var pager = state.pager;
        if (!pager) return;

        if (total <= PAGE_SIZE) {
            pager.style.display = 'none';
            return;
        }
        pager.style.display = 'flex';

        var start = (state.page - 1) * PAGE_SIZE + 1;
        var end = Math.min(state.page * PAGE_SIZE, total);
        var html = '<span class="pg-info">Showing <strong>' + start + '&ndash;' + end +
            '</strong> of <strong>' + total + '</strong></span><div class="pg-buttons">';

        html += '<button type="button" data-pg="prev"' + (state.page === 1 ? ' disabled' : '') + '>Prev</button>';

        pageNumbers(state.page, pages).forEach(function (page) {
            if (page === '...') {
                html += '<span class="pg-ellipsis">&hellip;</span>';
            } else {
                html += '<button type="button" data-pg="' + page + '"' +
                    (page === state.page ? ' class="pg-active" aria-current="page"' : '') + '>' + page + '</button>';
            }
        });

        html += '<button type="button" data-pg="next"' + (state.page === pages ? ' disabled' : '') + '>Next</button>';
        html += '</div>';
        pager.innerHTML = html;
    }

    function observe(state, tbody) {
        if (!state.observer) return;
        state.observer.observe(tbody, {
            childList: true,
            subtree: true,
            attributes: true,
            attributeFilter: ['style', 'class']
        });
    }

    function render(table) {
        var state = states.get(table);
        if (!state) return;

        if (state.timer) {
            clearTimeout(state.timer);
            state.timer = null;
        }

        var tbody = table.tBodies[0];
        if (!tbody) return;

        if (state.observer) state.observer.disconnect();

        var all = countableRows(tbody);
        all.forEach(function (row) { row.classList.remove('pg-hide'); });

        var eligible = all.filter(function (row) { return !isFilteredOut(row); });

        var positions = new Map();
        all.forEach(function (row, index) { positions.set(row, index); });
        var signature = eligible.map(function (row) { return positions.get(row); }).join(',');

        // A new filter/sort result starts again on page 1.
        if (signature !== state.signature) {
            state.signature = signature;
            state.page = 1;
        }

        var total = eligible.length;
        var pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
        if (state.page > pages) state.page = pages;
        if (state.page < 1) state.page = 1;

        var start = (state.page - 1) * PAGE_SIZE;
        var end = start + PAGE_SIZE;
        eligible.forEach(function (row, index) {
            if (index < start || index >= end) row.classList.add('pg-hide');
        });

        updatePager(state, total, pages);
        observe(state, tbody);
    }

    function schedule(table) {
        var state = states.get(table);
        if (!state) return;
        if (state.timer) clearTimeout(state.timer);
        state.timer = setTimeout(function () {
            state.timer = null;
            render(table);
        }, 30);
    }

    function setup(table) {
        if (isSkippedTable(table) || states.has(table)) return;

        var tbody = table.tBodies[0];
        var state = {
            page: 1,
            signature: null,
            pager: null,
            observer: null,
            timer: null
        };
        states.set(table, state);

        // Put the controls outside a horizontally scrolling table wrapper.
        var host = table.closest('.overflow-x-auto') || table;
        var pager = document.createElement('div');
        pager.className = 'pg-pagination';
        pager.setAttribute('data-pg-pager', '');
        pager.style.display = 'none';
        host.insertAdjacentElement('afterend', pager);
        state.pager = pager;

        pager.addEventListener('click', function (event) {
            var button = event.target.closest('button[data-pg]');
            if (!button || button.disabled) return;

            var value = button.getAttribute('data-pg');
            if (value === 'prev') {
                state.page -= 1;
            } else if (value === 'next') {
                state.page += 1;
            } else {
                state.page = parseInt(value, 10) || 1;
            }
            render(table);
        });

        state.observer = new MutationObserver(function () { schedule(table); });
        observe(state, tbody);

        render(table);
    }

    function setupAll() {
        document.querySelectorAll('main table, table').forEach(setup);
    }

    function init() {
        injectStyles();
        // Pages that already paginate server-side already show a Pages nav.
        if (hasServerPagination()) return;
        setupAll();

        // Tables (and rows) can be rendered after load by the page's own
        // filters/AJAX. Pick those up too, without scanning on every mutation.
        var scanTimer = null;
        var observer = new MutationObserver(function (records) {
            var relevant = records.some(function (record) {
                if (record.type !== 'childList') return false;
                return Array.prototype.some.call(record.addedNodes, function (node) {
                    return node.nodeType === 1 &&
                        (node.tagName === 'TABLE' || node.querySelector &&
                            (node.querySelector('table') || node.tagName === 'TBODY'));
                });
            });
            if (!relevant) return;
            if (scanTimer) clearTimeout(scanTimer);
            scanTimer = setTimeout(function () {
                scanTimer = null;
                setupAll();
            }, 60);
        });
        observer.observe(document.body, { childList: true, subtree: true });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
