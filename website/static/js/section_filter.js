/* 2026-11 audit round 2 (2.4): the Section dropdown only lists sections of the chosen
 * program (and year level), one entry per real section. Works with the existing filters:
 * #programFilter (program title), #yearLevelFilter, #sectionFilter (section id). */
(function () {
    'use strict';
    function init() {
        var sec = document.getElementById('sectionFilter');
        if (!sec) return;
        var prog = document.getElementById('programFilter');
        var year = document.getElementById('yearLevelFilter');
        function refresh() {
            var p = prog && prog.value !== 'all' ? prog.value : '';
            var y = year && year.value !== 'all' ? year.value : '';
            var selectedHidden = false;
            Array.prototype.forEach.call(sec.options, function (o) {
                if (!o.dataset.program && !o.dataset.yearLevel) return;        // All / Unassigned
                var show = (!p || o.dataset.program === p) && (!y || o.dataset.yearLevel === y);
                o.hidden = !show;
                o.disabled = !show;                                             // iOS ignores hidden options
                if (!show && o.selected) selectedHidden = true;
            });
            if (selectedHidden) {
                sec.value = 'all';
                sec.dispatchEvent(new Event('change', { bubbles: true }));
            }
        }
        if (prog) prog.addEventListener('change', refresh);
        if (year) year.addEventListener('change', refresh);
        refresh();
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
})();
