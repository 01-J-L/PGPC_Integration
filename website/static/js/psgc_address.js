/* 2026-12-D (F9): cascading Region -> Province -> City/Municipality -> Barangay dropdowns.
   Data: static/psgc/index.json (regions + provinces) and static/psgc/p/<province>.json (cities +
   barangays), bundled with the app - no internet call. Each widget is a [data-psgc] element with
   four <select data-level> and optional data-region/-province/-city/-barangay to pre-select.
   Fires 'change' on each select it fills, so floating labels / autosave stay in step. */
(function () {
    'use strict';
    var cache = {};
    var filling = false;      // events dispatched by fill() itself are not user/autosave changes
    function getJSON(url) {
        if (!cache[url]) {
            cache[url] = fetch(url, {credentials: 'same-origin'}).then(function (r) {
                if (!r.ok) throw new Error('PSGC data not found: ' + url);
                return r.json();
            });
        }
        return cache[url];
    }
    function fill(sel, items, placeholder, chosen) {
        sel.innerHTML = '';
        var o = document.createElement('option');
        o.value = ''; o.textContent = placeholder; sel.appendChild(o);
        items.forEach(function (it) {
            var op = document.createElement('option');
            op.value = it[0]; op.textContent = it[1];
            if (chosen && chosen === it[0]) op.selected = true;
            sel.appendChild(op);
        });
        sel.disabled = items.length === 0;
        filling = true;
        try { sel.dispatchEvent(new Event('change', {bubbles: true})); } finally { filling = false; }
    }
    function init(box) {
        if (box.dataset.psgcReady) return;
        box.dataset.psgcReady = '1';
        var base = box.dataset.psgcBase || '/static/psgc';
        var s = {};
        ['region', 'province', 'city', 'barangay'].forEach(function (l) { s[l] = box.querySelector('[data-level="' + l + '"]'); });
        var want = {region: box.dataset.region, province: box.dataset.province, city: box.dataset.city, barangay: box.dataset.barangay};
        var index = null, provData = null;
        function regionChanged(keep) {
            var r = (index.regions || []).filter(function (x) { return x.c === s.region.value; })[0];
            fill(s.province, r ? r.p.map(function (p) { return [p.c, p.n]; }) : [], 'Select province', keep ? want.province : '');
            if (r && r.p.length === 1 && !s.province.value) { s.province.value = r.p[0].c; }   // NCR: Metro Manila
            return provinceChanged(keep);
        }
        function provinceChanged(keep) {
            fill(s.city, [], 'Select city / municipality'); fill(s.barangay, [], 'Select barangay');
            if (!s.province.value) return Promise.resolve();
            return getJSON(base + '/p/' + s.province.value + '.json').then(function (d) {
                provData = d;
                fill(s.city, d.c.map(function (c) { return [c.c, c.n]; }), 'Select city / municipality', keep ? want.city : '');
                return cityChanged(keep);
            });
        }
        function cityChanged(keep) {
            var c = provData && provData.c.filter(function (x) { return x.c === s.city.value; })[0];
            fill(s.barangay, c ? c.b : [], 'Select barangay', keep ? want.barangay : '');
        }
        getJSON(base + '/index.json').then(function (d) {
            index = d;
            fill(s.region, d.regions.map(function (r) { return [r.c, r.n]; }), 'Select region', want.region);
            // user changes AND values restored by form_autosave.js (it fires 'change'), not our own fills
            s.region.addEventListener('change', function () { if (!filling) regionChanged(false); });
            s.province.addEventListener('change', function () { if (!filling) provinceChanged(false); });
            s.city.addEventListener('change', function () { if (!filling) cityChanged(false); });
            if (s.region.value) regionChanged(true);
        }).catch(function (err) {
            box.insertAdjacentHTML('beforeend', '<p class="text-xs text-red-700 sm:col-span-2">The address lists could not be loaded. Reload the page.</p>');
            if (window.console) console.warn(err);
        });
    }
    function all() { document.querySelectorAll('[data-psgc]').forEach(init); }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', all); else all();
    window.PGPCPsgc = {init: init};
})();
