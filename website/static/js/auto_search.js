/* 2026-12-D (F7): search as you type on Accounting / Cashier (and staff list) pages.

   Markup: <form method="GET" data-auto-search> ... </form> and one or more
   [data-auto-search-results] elements that the server renders for the same URL.
   - text/search inputs: debounce 300 ms; runs at 2+ characters, or when the box is emptied
     (= show all); selects / dates run at once;
   - the request is the form's own GET (every other filter is kept), the previous request is
     aborted when a new one starts (AbortController), the result containers are swapped in place
     and the URL is updated with history.replaceState, so Back / Refresh keep the search;
   - Enter and the button still submit the form normally (also the no-JS fallback).
   Nothing happens on a page without a [data-auto-search-results] element. */
(function () {
    'use strict';
    var DEBOUNCE = 300, MIN_CHARS = 2;

    function setup(form) {
        if (form.dataset.autoSearchReady) return;
        form.dataset.autoSearchReady = '1';
        if (!document.querySelector('[data-auto-search-results]')) return;
        var timer = null, ctrl = null, lastUrl = null;

        function urlFor() {
            var action = form.getAttribute('action') || window.location.pathname;
            var params = new URLSearchParams();
            new FormData(form).forEach(function (v, k) { if (typeof v === 'string' && v !== '') params.append(k, v); });
            var qs = params.toString();
            return action.split('?')[0] + (qs ? '?' + qs : '');
        }

        function run() {
            var url = urlFor();
            if (url === lastUrl) return;
            lastUrl = url;
            if (ctrl) ctrl.abort();
            ctrl = window.AbortController ? new AbortController() : null;
            form.setAttribute('aria-busy', 'true');
            fetch(url, {credentials: 'same-origin', headers: {'X-Requested-With': 'fetch'}, signal: ctrl ? ctrl.signal : undefined})
                .then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.text(); })
                .then(function (html) {
                    var doc = new DOMParser().parseFromString(html, 'text/html');
                    var fresh = doc.querySelectorAll('[data-auto-search-results]');
                    var mine = document.querySelectorAll('[data-auto-search-results]');
                    if (!fresh.length || fresh.length !== mine.length) { window.location.href = url; return; }
                    mine.forEach(function (el, i) { el.innerHTML = fresh[i].innerHTML; });
                    if (window.history && history.replaceState) history.replaceState(history.state, '', url);
                    document.dispatchEvent(new CustomEvent('pgpc:auto-search-updated', {detail: {url: url}}));
                })
                .catch(function (err) { if (err && err.name !== 'AbortError' && window.console) console.warn('auto-search:', err); })
                .then(function () { form.removeAttribute('aria-busy'); });
        }

        form.addEventListener('input', function (e) {
            var t = e.target;
            if (!t || t.tagName !== 'INPUT' || !/^(text|search)$/i.test(t.type || 'text')) return;
            clearTimeout(timer);
            var v = (t.value || '').trim();
            if (v.length > 0 && v.length < MIN_CHARS) return;
            timer = setTimeout(run, DEBOUNCE);
        });
        form.addEventListener('change', function (e) {
            var t = e.target;
            if (t && (t.tagName === 'SELECT' || /^(date|checkbox|radio)$/i.test(t.type || ''))) { clearTimeout(timer); run(); }
        });
        lastUrl = urlFor();
    }

    function all() { document.querySelectorAll('form[data-auto-search]').forEach(setup); }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', all); else all();
})();
