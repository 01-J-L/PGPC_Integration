/* 2026-12-D (F1): apply the Form Settings (show/hide, required/optional, read-only) to a student form.
   PGPCFormSettings.apply(form, map, opts): map = {inputName: {v: visible, r: required, e: editable, g: group}}
   rendered by the server (website/form_settings.py). Runs synchronously right after the form, before the
   form's own validation scripts collect their [required] fields. The SERVER enforces the same rules;
   this only shapes the page.
   - hidden: the field's block is hidden, its controls disabled (not posted) and never required;
   - optional / required: the required attribute and the red * of the label follow the switch;
   - read-only (opts.editing and e = false): controls disabled with a short note. */
(function () {
    'use strict';
    function controls(form, name) { return Array.prototype.slice.call(form.querySelectorAll('[name="' + name + '"]')); }
    function block(form, els, groupNames) {
        // the largest ancestor that holds only this field (or its group): label + control(s)
        var node = els[0].parentElement, best = null, depth = 0;
        while (node && node !== form && depth < 6) {
            if (node.matches('form, section, fieldset, [data-step], .step, [id^="step"], .form-section')) break;
            var named = Array.prototype.filter.call(node.querySelectorAll('[name]'), function (c) {
                return c.type !== 'hidden' || groupNames.indexOf(c.name) >= 0;
            });
            if (named.some(function (c) { return groupNames.indexOf(c.name) < 0; })) break;
            if (node.querySelector('button, [type=submit]')) break;
            best = node; node = node.parentElement; depth++;
        }
        return best || els[0];
    }
    function stars(box) {
        return Array.prototype.filter.call(box.querySelectorAll('span'), function (s) {
            return /^\s*\*\s*$/.test(s.textContent) && /red/.test(s.className);
        });
    }
    function apply(form, map, opts) {
        if (!form || !map) return;
        opts = opts || {};
        var groups = {};
        Object.keys(map).forEach(function (n) { var g = map[n].g || n; (groups[g] = groups[g] || []).push(n); });
        var done = {};
        Object.keys(map).forEach(function (name) {
            var s = map[name], g = s.g || name;
            var els = controls(form, name);
            if (!els.length) return;
            var names = groups[g] || [name];
            var box = block(form, els, names);
            if (!s.v) {
                box.hidden = true; box.setAttribute('data-ff-hidden', g);
                els.forEach(function (el) { el.required = false; el.disabled = true; });
                return;
            }
            if (opts.editing && s.e === false) {
                els.forEach(function (el) { el.disabled = true; el.required = false; });
                if (!done[g + ':ro']) {
                    done[g + ':ro'] = 1;
                    var note = document.createElement('p');
                    note.className = 'text-xs text-gray-500 mt-1 ff-readonly-note';
                    note.textContent = 'This field can no longer be changed online. Contact the Registrar\'s Office.';
                    box.appendChild(note);
                }
                return;
            }
            if (!s.r) els.forEach(function (el) { el.setAttribute('data-ff-optional', '1'); });
            if (s.keep) return;                       // the template already knows (new / existing student)
            var isRadio = els[0].type === 'radio' || els[0].type === 'checkbox';
            els.forEach(function (el) {
                // 2026-12 (fix): the "Others" strand text box is required only when the
                // student picks "Others"; its own script owns that switch. Forcing it here
                // made a hidden input required and blocked the whole form from submitting.
                if (el.hasAttribute('data-ff-conditional')) return;
                el.required = !!s.r && !el.hasAttribute('data-has-file');
            });
            if (isRadio && !s.r) els.forEach(function (el) { el.required = false; });
            if (!done[g + ':star']) {
                done[g + ':star'] = 1;
                var st = stars(box);
                st.forEach(function (x) { x.style.display = s.r ? '' : 'none'; });
                if (s.r && !st.length) {
                    var lab = box.querySelector('label');
                    if (lab && !lab.querySelector('input')) {
                        var star = document.createElement('span'); star.className = 'text-red-500 ff-star'; star.textContent = ' *';
                        lab.appendChild(star);
                    }
                }
            }
        });
    }
    window.PGPCFormSettings = {apply: apply};
})();
