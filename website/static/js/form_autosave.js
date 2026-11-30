/* PGPC form autosave and draft recovery (2026-11 audit, 6.1).
 *
 * PGPCAutosave.init({ form: <form>, key: 'admission'|'enrollment'|'re_enrollment',
 *                     url: '/student/form-draft/<key>', applicantId: 123 });
 *
 * - Saves to the SERVER (never localStorage/sessionStorage) 1.5 s after the last change.
 * - Shows "Saving...", "Saved", "Unable to save - retrying" next to the form.
 * - Retries with back-off when the connection is poor; saves once more when the page
 *   is hidden or closed (fetch keepalive).
 * - On load, restores the last saved draft and says so (with a Discard button).
 * - Passwords, tokens and file inputs are never sent.
 */
(function () {
    'use strict';
    var SKIP = /(password|passwd|csrf|token|captcha|otp|_file_input$|^photo$)/i;

    function fields(form) {
        return Array.prototype.filter.call(form.elements, function (el) {
            if (!el.name || el.disabled || SKIP.test(el.name)) return false;
            var t = (el.type || '').toLowerCase();
            return !(t === 'file' || t === 'password' || t === 'submit' || t === 'button' || t === 'reset' || t === 'hidden');
        });
    }

    function serialize(form) {
        var data = {};
        fields(form).forEach(function (el) {
            var t = (el.type || '').toLowerCase();
            if (t === 'checkbox') {
                if (!(el.name in data)) data[el.name] = [];
                if (el.checked) data[el.name].push(el.value);
            } else if (t === 'radio') {
                if (el.checked) data[el.name] = el.value;
                else if (!(el.name in data)) data[el.name] = '';
            } else if (el.tagName === 'SELECT' && el.multiple) {
                data[el.name] = Array.prototype.filter.call(el.options, function (o) { return o.selected; })
                    .map(function (o) { return o.value; });
            } else {
                data[el.name] = el.value;
            }
        });
        return data;
    }

    function setSelect(el, value, attempt) {
        var ok = Array.prototype.some.call(el.options, function (o) { return o.value === value; });
        if (ok) {
            if (el.value !== value) { el.value = value; el.dispatchEvent(new Event('change', { bubbles: true })); }
            return;
        }
        // options filled later by script (e.g. sections after program/year): try again
        if (attempt < 6) setTimeout(function () { setSelect(el, value, attempt + 1); }, 300 * (attempt + 1));
    }

    function restore(form, data) {
        var n = 0;
        fields(form).forEach(function (el) {
            if (!(el.name in data) || el.readOnly) return;
            var v = data[el.name], t = (el.type || '').toLowerCase();
            if (t === 'checkbox') {
                var on = Array.isArray(v) ? v.indexOf(el.value) !== -1 : v === el.value;
                if (el.checked !== on) { el.checked = on; el.dispatchEvent(new Event('change', { bubbles: true })); n++; }
            } else if (t === 'radio') {
                if (el.value === v && !el.checked) { el.checked = true; el.dispatchEvent(new Event('change', { bubbles: true })); n++; }
            } else if (el.tagName === 'SELECT') {
                if (typeof v === 'string' && v !== '' && el.value !== v) { setSelect(el, v, 0); n++; }
            } else if (typeof v === 'string' && v !== '' && el.value !== v) {
                el.value = v; el.dispatchEvent(new Event('input', { bubbles: true })); n++;
            }
        });
        return n;
    }

    function indicator(form) {
        var box = document.createElement('div');
        box.className = 'pgpc-autosave';
        box.setAttribute('role', 'status');
        box.setAttribute('aria-live', 'polite');
        box.style.cssText = 'position:fixed;right:12px;bottom:calc(12px + env(safe-area-inset-bottom,0px));z-index:60;' +
            'font:500 13px/1.2 system-ui,-apple-system,Segoe UI,sans-serif;padding:8px 12px;border-radius:999px;' +
            'background:#fff;border:1px solid #e5e7eb;box-shadow:0 4px 14px rgba(0,0,0,.08);color:#374151;display:none';
        document.body.appendChild(box);
        return function (state, text) {
            var colors = { saving: '#2563eb', saved: '#15803d', error: '#b91c1c', info: '#374151' };
            box.style.display = 'block';
            box.style.color = colors[state] || colors.info;
            box.textContent = text;
        };
    }

    function banner(form, when, onDiscard) {
        var b = document.createElement('div');
        b.setAttribute('role', 'status');
        b.style.cssText = 'margin:0 0 16px;padding:10px 14px;border-radius:10px;background:#eff6ff;color:#1e3a8a;' +
            'border:1px solid #bfdbfe;font-size:14px;display:flex;flex-wrap:wrap;gap:8px;align-items:center';
        b.innerHTML = '<span style="flex:1;min-width:200px"></span>';
        b.firstChild.textContent = 'We restored the information you entered earlier' + (when ? ' (saved ' + when + ')' : '') + '.';
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.textContent = 'Discard draft';
        btn.style.cssText = 'padding:6px 12px;border-radius:8px;border:1px solid #93c5fd;background:#fff;color:#1e3a8a;min-height:36px';
        btn.addEventListener('click', function () { onDiscard(); b.remove(); });
        b.appendChild(btn);
        form.parentNode.insertBefore(b, form);
    }

    function init(opts) {
        var form = opts.form, url = opts.url;
        if (!form || !url || !window.fetch) return;
        var show = indicator(form), timer = null, inFlight = false, dirty = false, retry = 0, last = null, disabled = false;
        var qs = opts.applicantId ? ('?applicant_id=' + encodeURIComponent(opts.applicantId)) : '';

        function save(keepalive) {
            if (disabled) return;
            var data = serialize(form), body = JSON.stringify({ data: data, applicant_id: opts.applicantId || null });
            if (body === last) { dirty = false; return; }
            if (inFlight && !keepalive) { dirty = true; return; }
            inFlight = true; dirty = false;
            show('saving', 'Saving…');
            fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' },
                         body: body, credentials: 'same-origin', keepalive: !!keepalive })
                .then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { return { r: r, j: j }; }); })
                .then(function (x) {
                    inFlight = false;
                    if (x.r.ok && x.j.success) {
                        last = body; retry = 0; show('saved', 'Saved');
                        if (dirty) schedule();
                    } else if (x.r.status === 409 || x.r.status === 403) {
                        disabled = true; show('info', x.j.message || 'This form can no longer be saved.');
                    } else {
                        throw new Error(x.j.message || ('HTTP ' + x.r.status));
                    }
                })
                .catch(function () {
                    inFlight = false; dirty = true; retry = Math.min(retry + 1, 6);
                    show('error', 'Unable to save – retrying…');
                    clearTimeout(timer);
                    timer = setTimeout(function () { save(false); }, Math.min(30000, 1500 * Math.pow(2, retry)));
                });
        }
        function schedule() { clearTimeout(timer); timer = setTimeout(function () { save(false); }, opts.delay || 1500); }

        fetch(url + qs, { headers: { 'Accept': 'application/json' }, credentials: 'same-origin' })
            .then(function (r) { return r.ok ? r.json() : {}; })
            .then(function (j) {
                if (j && j.data && Object.keys(j.data).length) {
                    var n = restore(form, j.data);
                    last = JSON.stringify({ data: serialize(form), applicant_id: opts.applicantId || null });
                    if (n) banner(form, j.updated_at || '', function () {
                        fetch(url + '/discard', { method: 'POST', headers: { 'Accept': 'application/json' }, credentials: 'same-origin',
                                                   body: JSON.stringify({}) }).then(function () { window.location.reload(); });
                    });
                } else {
                    last = JSON.stringify({ data: serialize(form), applicant_id: opts.applicantId || null });
                }
                if (j && j.locked) { disabled = true; }
            })
            .catch(function () { /* offline: saving still works later */ });

        form.addEventListener('input', schedule);
        form.addEventListener('change', schedule);
        document.addEventListener('visibilitychange', function () { if (document.visibilityState === 'hidden') save(true); });
        window.addEventListener('pagehide', function () { save(true); });
        // a real submit: stop autosaving (the server deletes the draft with the submission)
        form.addEventListener('submit', function (e) {
            setTimeout(function () { if (!e.defaultPrevented) { disabled = true; clearTimeout(timer); } }, 0);
        });
    }

    window.PGPCAutosave = { init: init, serialize: serialize, restore: restore };
})();
