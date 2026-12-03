/* 2026-12-D (F5): floating labels for every student form marked <form data-float-labels>.
   For each <label> that belongs to ONE text-like control (input text/email/tel/number/date/
   password/search/url, select, textarea) the script:
     - links them (<label for=id>; an id is added when missing - names are never changed);
     - puts them in a .fl-field box with the label AFTER the control (CSS ~ selector);
     - keeps .fl-active up to date for select, date, browser autofill, form_autosave.js drafts
       and values filled in by the server or by other scripts.
   Radios, checkboxes, files and hidden inputs are left as they are. A control inside a
   positioned wrapper (.relative, e.g. a password field with an eye button) uses that wrapper. */
(function () {
    'use strict';
    var TEXTLIKE = /^(text|email|tel|number|date|datetime-local|month|time|password|search|url)$/i;
    var uid = 0;

    function isFloatable(el) {
        if (!el || el.disabled && el.type === 'hidden') return false;
        if (el.closest('[data-no-float]')) return false;
        if (el.tagName === 'SELECT' && !el.multiple) return true;
        if (el.tagName === 'TEXTAREA') return true;
        return el.tagName === 'INPUT' && TEXTLIKE.test(el.type || 'text');
    }
    function controlFor(label, form) {
        if (label.htmlFor) {
            var byId = document.getElementById(label.htmlFor);
            return byId && form.contains(byId) && isFloatable(byId) ? byId : null;
        }
        if (label.querySelector('input,select,textarea')) return null;           // wrapping label (radio/checkbox)
        var sib = label.nextElementSibling;
        while (sib && (sib.tagName === 'BR' || sib.matches('p.text-xs, span.text-xs'))) sib = sib.nextElementSibling;
        if (!sib) return null;
        if (isFloatable(sib)) return sib;
        if (sib.matches('div, span') && !sib.querySelector('label')) {
            var ctl = Array.prototype.filter.call(sib.querySelectorAll('input,select,textarea'), function (c) { return c.type !== 'hidden'; });
            if (ctl.length === 1 && isFloatable(ctl[0])) return ctl[0];
        }
        return null;
    }
    function hasValue(el) {
        if (el.tagName === 'SELECT') return true;               // a select always shows a text
        if (/^(date|datetime-local|month|time)$/i.test(el.type)) return true;
        try { if (el.matches(':-webkit-autofill')) return true; } catch (e) { /* Firefox */ }
        try { if (el.matches(':autofill')) return true; } catch (e) { /* older browsers */ }
        return el.value !== '' && el.value != null;
    }
    function setVar(box, name, value) {
        if (box.style.getPropertyValue(name) !== value) box.style.setProperty(name, value);
    }
    function place(box, el, label) {
        var rest = el.offsetTop + Math.max(0, (Math.min(el.offsetHeight, 48) - 18) / 2);
        setVar(box, '--fl-rest', rest + 'px');
        setVar(box, '--fl-up', (el.offsetTop - 9) + 'px');
        if (el.tagName === 'TEXTAREA') label.classList.add('fl-textarea');
    }
    function refresh(box) {
        var el = box.__flControl;
        if (el) box.classList.toggle('fl-active', hasValue(el));
    }
    function enhance(form) {
        if (form.__flDone) return;
        form.__flDone = true;
        var boxes = [];
        Array.prototype.slice.call(form.querySelectorAll('label')).forEach(function (label) {
            if (label.closest('.fl-field') || label.closest('[data-no-float]')) return;
            var el = controlFor(label, form);
            if (!el || el.closest('.fl-field')) return;
            if (!el.id) el.id = 'fl-' + (el.name || 'f').replace(/[^\w-]/g, '') + '-' + (++uid);
            label.htmlFor = el.id;
            var box;
            var parent = el.parentElement;
            if (parent !== label.parentElement && parent && /\brelative\b/.test(parent.className) &&
                parent.querySelectorAll('input,select,textarea').length === 1) {
                box = parent;                                      // positioned wrapper (icon, eye button)
            } else {
                box = document.createElement('div');
                el.parentNode.insertBefore(box, el);
                box.appendChild(el);
            }
            box.classList.add('fl-field');
            if (el.nextSibling) box.insertBefore(label, el.nextSibling); else box.appendChild(label);
            label.classList.add('fl-label');
            label.classList.remove('sr-only');                   // a screen-reader-only label becomes the visible one
            if (el.tagName !== 'SELECT' && !el.hasAttribute('placeholder')) el.setAttribute('placeholder', ' ');
            box.__flControl = el;
            boxes.push([box, el, label]);
        });
        // controls that only have a placeholder ("Last name", "Postal Code"...) get a real label from it
        Array.prototype.slice.call(form.querySelectorAll('input, textarea')).forEach(function (el) {
            if (!isFloatable(el) || el.closest('.fl-field') || el.type === 'hidden') return;
            var ph = (el.getAttribute('placeholder') || '').trim();
            if (!ph || el.labels && el.labels.length) return;
            if (!el.id) el.id = 'fl-' + (el.name || 'f').replace(/[^\w-]/g, '') + '-' + (++uid);
            var label = document.createElement('label');
            label.htmlFor = el.id;
            label.textContent = ph + (el.required ? ' *' : '');
            var box = document.createElement('div');
            el.parentNode.insertBefore(box, el);
            box.appendChild(el);
            box.appendChild(label);
            box.className = 'fl-field';
            label.className = 'fl-label';
            box.__flControl = el;
            boxes.push([box, el, label]);
        });
        function layout() { boxes.forEach(function (b) { if (b[0].offsetParent !== null) place(b[0], b[1], b[2]); refresh(b[0]); }); }
        layout();
        form.addEventListener('input', function (e) { var b = e.target.closest && e.target.closest('.fl-field'); if (b) refresh(b); }, true);
        form.addEventListener('change', function (e) { var b = e.target.closest && e.target.closest('.fl-field'); if (b) refresh(b); }, true);
        // autofill (no event in some browsers) and late scripts / drafts: re-check for a few seconds
        var n = 0, t = setInterval(function () { layout(); if (++n > 12) clearInterval(t); }, 250);
        window.addEventListener('resize', layout);
        document.addEventListener('pgpc:step-shown', layout);
        // a hidden step becoming visible needs its offsets measured again
        if (window.MutationObserver) {
            var pending = false;
            new MutationObserver(function (records) {
                var relevant = records.some(function (r) {
                    return !(r.target.classList && (r.target.classList.contains('fl-field') || r.target.classList.contains('fl-label')));
                });
                if (!relevant || pending) return;
                pending = true;
                (window.requestAnimationFrame || setTimeout)(function () { pending = false; layout(); });
            }).observe(form, {attributes: true, subtree: true, attributeFilter: ['class', 'style', 'hidden']});
        }
        form.__flLayout = layout;
    }
    function all() { document.querySelectorAll('form[data-float-labels]').forEach(enhance); }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', all); else all();
    window.PGPCFloatingLabels = {enhance: enhance, refreshAll: all};
})();
