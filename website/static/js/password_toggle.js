/* Show / hide password for student password fields marked with data-pw-toggle.
   The eye button stays hidden until the field has a value (i.e. the student has
   started/finished entering the password) and then toggles the input between
   password and text. The server still receives the same field name/value. */
(function () {
    'use strict';

    var EYE = 'ri-eye-line';
    var EYE_OFF = 'ri-eye-off-line';

    function enhance(input) {
        if (input.__pwToggle) return;
        input.__pwToggle = true;

        var box = input.closest('.fl-field');
        if (!box) {
            var parent = input.parentElement;
            if (parent && /\brelative\b/.test(parent.className || '') &&
                parent.querySelectorAll('input,select,textarea').length === 1) {
                box = parent;
            } else {
                box = document.createElement('div');
                box.className = 'relative pw-toggle-wrap';
                input.parentNode.insertBefore(box, input);
                box.appendChild(input);
            }
        }
        box.classList.add('pw-toggle-wrap');
        input.classList.add('pw-toggle-input');

        var button = document.createElement('button');
        button.type = 'button';
        button.className = 'pw-toggle-btn';
        button.setAttribute('aria-label', 'Show password');
        button.setAttribute('aria-pressed', 'false');
        button.title = 'Show password';
        button.innerHTML = '<i class="' + EYE + '" aria-hidden="true"></i>';
        box.appendChild(button);

        function hasValue() {
            return input.value !== null && input.value !== '';
        }

        function sync() {
            var visible = hasValue() || input.type === 'text';
            var display = visible ? '' : 'none';
            if (button.style.display !== display) button.style.display = display;
        }

        button.addEventListener('click', function (event) {
            event.preventDefault();
            var showing = input.type === 'text';
            input.type = showing ? 'password' : 'text';
            button.setAttribute('aria-pressed', showing ? 'false' : 'true');
            button.setAttribute('aria-label', showing ? 'Show password' : 'Hide password');
            button.title = showing ? 'Show password' : 'Hide password';
            button.innerHTML = '<i class="' + (showing ? EYE : EYE_OFF) + '" aria-hidden="true"></i>';
            input.focus();
            try {
                var end = input.value.length;
                input.setSelectionRange(end, end);
            } catch (e) { /* some input types do not support selection */ }
        });

        ['input', 'change', 'keyup', 'blur'].forEach(function (name) {
            input.addEventListener(name, sync);
        });

        // Password managers / browser autofill can set the value without an event.
        var checks = 0;
        var timer = setInterval(function () {
            sync();
            if (++checks > 20) clearInterval(timer);
        }, 250);

        sync();
    }

    function init() {
        document.querySelectorAll('input[type="password"][data-pw-toggle]').forEach(enhance);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
    window.PGPCPasswordToggle = { enhance: enhance };
})();
