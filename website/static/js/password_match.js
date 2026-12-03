/* 2026-12-D (F6): live "Passwords match" / "Passwords do not match" under the Confirm Password field.

   Pairs: [data-pw-new] + [data-pw-confirm] in the same form, or by name:
   password + confirm_password (create account, reset) and new_password + confirm_new_password
   (change password). Updates on every keystroke in EITHER field (so editing the first password
   after the confirmation is handled), colours the border, and shows the length rule live when the
   page has no rule of its own. Submitting while they differ is blocked with the message.
   The server still checks everything (auth.py) - this is only the early warning. */
(function () {
    'use strict';
    var PAIRS = [['password', 'confirm_password'], ['new_password', 'confirm_new_password']];
    var OK = '#15803d', BAD = '#b91c1c';

    function pairIn(form) {
        var a = form.querySelector('[data-pw-new]'), b = form.querySelector('[data-pw-confirm]');
        if (a && b) return [a, b];
        for (var i = 0; i < PAIRS.length; i++) {
            a = form.querySelector('input[name="' + PAIRS[i][0] + '"]');
            b = form.querySelector('input[name="' + PAIRS[i][1] + '"]');
            if (a && b) return [a, b];
        }
        return null;
    }
    function after(el) { var box = el.closest('.fl-field, .relative') || el; return box; }

    function setup(form) {
        var p = pairIn(form);
        if (!p || form.__pwMatch) return;
        form.__pwMatch = true;
        var pw = p[0], cf = p[1];
        var min = parseInt(pw.getAttribute('minlength') || '8', 10) || 8;
        var msg = document.createElement('p');
        msg.className = 'pw-match-msg';
        msg.id = (cf.id || cf.name) + '-match';
        msg.setAttribute('aria-live', 'polite');
        msg.style.cssText = 'font-size:12px;margin:4px 2px 0;font-weight:600;min-height:1em;';
        var host = after(cf);
        host.parentNode.insertBefore(msg, host.nextSibling);
        cf.setAttribute('aria-describedby', ((cf.getAttribute('aria-describedby') || '') + ' ' + msg.id).trim());
        var rule = null;
        if (!form.querySelector('#password-rule, .password-rule')) {
            rule = document.createElement('p');
            rule.className = 'pw-rule-msg';
            rule.setAttribute('aria-live', 'polite');
            rule.style.cssText = 'font-size:12px;margin:4px 2px 0;color:#6b7280;';
            var h = after(pw);
            h.parentNode.insertBefore(rule, h.nextSibling);
        }
        function border(el, colour) {           // !important: some pages style their inputs with !important
            if (colour) { el.style.setProperty('border-color', colour, 'important'); el.style.setProperty('box-shadow', '0 0 0 1px ' + colour, 'important'); }
            else { el.style.removeProperty('border-color'); el.style.removeProperty('box-shadow'); }
        }
        function update() {
            if (rule) {
                var long = pw.value.length >= min;
                rule.style.color = pw.value === '' ? '#6b7280' : (long ? OK : BAD);
                rule.textContent = 'Password must contain at least ' + min + ' characters' +
                    (pw.value && !long ? ' (' + pw.value.length + '/' + min + ').' : '.');
            }
            if (cf.value === '') {
                msg.textContent = ''; border(cf, ''); cf.removeAttribute('aria-invalid'); cf.setCustomValidity('');
                return true;
            }
            var same = pw.value === cf.value;
            msg.textContent = same ? '✓ Passwords match' : '✗ Passwords do not match';
            msg.style.color = same ? OK : BAD;
            border(cf, same ? OK : BAD);
            cf.setAttribute('aria-invalid', same ? 'false' : 'true');
            cf.setCustomValidity(same ? '' : 'Passwords do not match');
            return same;
        }
        pw.addEventListener('input', update);
        cf.addEventListener('input', update);
        pw.addEventListener('change', update);
        cf.addEventListener('change', update);
        form.addEventListener('submit', function (e) {
            if (cf.value !== '' && pw.value !== cf.value) {
                e.preventDefault(); e.stopImmediatePropagation();
                update(); cf.focus();
            }
        }, true);
        update();
    }
    function all() { document.querySelectorAll('form').forEach(setup); }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', all); else all();
    window.PGPCPasswordMatch = {setup: setup};
})();
