/*
 * math_input: a typed math answer in a MathLive math field.
 *
 * The answer is one JSON value in the container's .annotation-data-input:
 *   {"latex": "...", "ascii_math": "..."}   ("" when the field is empty)
 * written on every edit and restored from the value the server sets.
 *
 * MathLive (static/vendor/mathlive-0.111.4, MIT) is loaded once, when the
 * first math_input on the page boots. It draws with the KaTeX fonts vendored
 * for math rendering and makes no sound. If it cannot load, a plain text box
 * takes LaTeX instead, so the question can still be answered.
 */
(function () {
    'use strict';

    var LIB = '/static/vendor/mathlive-0.111.4/mathlive.min.js';
    var FONTS = '/static/vendor/katex-0.18.11/fonts';
    var loading = null;

    function loadMathLive() {
        if (window.MathfieldElement) { return Promise.resolve(window.MathfieldElement); }
        if (loading) { return loading; }
        loading = new Promise(function (resolve, reject) {
            var s = document.createElement('script');
            s.src = LIB;
            s.async = true;
            s.onload = function () {
                var MF = window.MathfieldElement || (window.MathLive && window.MathLive.MathfieldElement);
                if (!MF) { reject(new Error('MathLive did not define MathfieldElement')); return; }
                try {
                    MF.fontsDirectory = FONTS;
                    MF.soundsDirectory = null;
                    MF.keypressSound = null;
                    MF.plonkSound = null;
                } catch (e) { /* older builds: defaults are fine */ }
                resolve(MF);
            };
            s.onerror = function () { loading = null; reject(new Error('Could not load ' + LIB)); };
            document.head.appendChild(s);
        });
        return loading;
    }

    function MathInput(root) {
        this.root = root;
        this.cfg = {};
        try { this.cfg = JSON.parse(root.getAttribute('data-mi-config') || '{}'); } catch (e) { this.cfg = {}; }
        this.input = root.querySelector('.annotation-data-input');
        this.host = root.querySelector('[data-mi-host]');
        this.fallback = root.querySelector('.mi-fallback');
        this.fallbackInput = root.querySelector('.mi-fallback-input');
        this.field = null;
    }

    /* The stored answer counts only when the server set it or this page
       wrote it: browsers restore hidden inputs across reloads. */
    MathInput.prototype.stored = function () {
        var h = this.input;
        if (!h || !h.value) { return ''; }
        if (h.getAttribute('data-server-set') !== 'true' && h.getAttribute('data-modified') !== 'true') { return ''; }
        try {
            var a = JSON.parse(h.value);
            return a && typeof a === 'object' && typeof a.latex === 'string' ? a.latex : '';
        } catch (e) {
            console.error('[math_input] stored answer unreadable', e);
            return '';
        }
    };

    MathInput.prototype.write = function (latex, ascii) {
        var h = this.input;
        if (!h) { return; }
        latex = (latex || '').trim();
        // An emptied field is written as an empty answer, not as "": an empty
        // input is left out of the save, so the server would keep the old one.
        // The empty answer still counts as unanswered (annotation_values).
        if (!latex && !h.value) { return; }
        var next = JSON.stringify({latex: latex, ascii_math: latex ? (ascii || '') : ''});
        if (next === h.value && h.getAttribute('data-modified') === 'true') { return; }
        h.value = next;
        h.setAttribute('data-modified', 'true');
        h.dispatchEvent(new Event('change', {bubbles: true}));
        h.dispatchEvent(new Event('input', {bubbles: true}));
    };

    MathInput.prototype.init = function () {
        var self = this;
        var start = this.stored();
        this.root.addEventListener('click', function (e) {
            var btn = e.target.closest && e.target.closest('[data-mi-action="clear"]');
            if (!btn) { return; }
            if (self.field) {
                self.field.value = '';
                self.field.focus();
            } else if (self.fallbackInput) {
                self.fallbackInput.value = '';
                self.fallbackInput.focus();
            }
            self.write('', '');
        });
        loadMathLive().then(function (MF) {
            self.mount(MF, start);
        }).catch(function (err) {
            console.error('[math_input]', err);
            self.useFallback(start);
        });
    };

    MathInput.prototype.mount = function (MF, start) {
        var self = this;
        var mf = new MF();
        var legend = this.root.querySelector('.mi-title');
        mf.classList.add('mi-field');
        // Math reads left to right in every language; on an RTL page the
        // field otherwise inherits rtl and flips its toolbar and caret.
        mf.setAttribute('dir', 'ltr');
        mf.setAttribute('aria-label', legend ? legend.textContent.trim() : (this.cfg.schema || 'math'));
        if (this.cfg.placeholder) { mf.setAttribute('placeholder', this.cfg.placeholder); }
        var policy = this.cfg.keyboard === 'off' ? 'manual' : (this.cfg.keyboard || 'auto');
        mf.mathVirtualKeyboardPolicy = policy;
        if (this.cfg.keyboard === 'off') { mf.classList.add('mi-no-keyboard'); }
        this.host.textContent = '';
        this.host.appendChild(mf);
        this.field = mf;
        if (start) { mf.value = start; }
        // Tab out of the field: MathLive moves focus itself, and from a field
        // added after load it went to the top of the page. Keep page order:
        // forward to the Clear button, backward to whatever precedes the field.
        mf.addEventListener('focus-out', function (ev) {
            var dir = ev.detail && ev.detail.direction;
            if (dir !== 'forward' && dir !== 'backward') { return; }
            ev.preventDefault();
            if (dir === 'forward') {
                var clear = self.root.querySelector('[data-mi-action="clear"]');
                if (clear) { clear.focus(); }
                return;
            }
            var all = Array.prototype.slice.call(document.querySelectorAll(
                'a[href], button:not([disabled]), input:not([type="hidden"]):not([disabled]), ' +
                'select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"]), math-field'));
            var visible = all.filter(function (el) { return el.offsetParent !== null || el === mf; });
            var i = visible.indexOf(mf);
            if (i > 0) { visible[i - 1].focus(); }
        });
        var save = function () {
            // MathLive writes compact LaTeX (\frac12, x^2); the scorer compares
            // a braced form, so either spelling of a key matches.
            var ascii = '';
            try { ascii = mf.getValue('ascii-math'); } catch (e) { ascii = ''; }
            self.write(mf.value, ascii);
        };
        mf.addEventListener('input', save);
        // A command still being typed (\alpha before its Space) is not in
        // mf.value yet. Leaving the field, which clicking Next or Previous
        // does first, finishes it and saves again.
        var finish = function () {
            try {
                if (mf.mode === 'latex') { mf.executeCommand('complete'); }
            } catch (e) { /* an older MathLive: save what there is */ }
            save();
        };
        mf.addEventListener('blur', finish);
        // Tab while a command is being typed: MathLive keeps it for the
        // command (three Tabs stayed in the field). Finish the command; the
        // same Tab then moves on.
        mf.addEventListener('keydown', function (ev) {
            if (ev.key === 'Tab' && mf.mode === 'latex') {
                try { mf.executeCommand('complete'); } catch (e) { /* older MathLive */ }
                save();
            }
        }, true);
        mf.addEventListener('change', save);
    };

    MathInput.prototype.useFallback = function (start) {
        var self = this;
        if (this.host) { this.host.hidden = true; }
        if (!this.fallback || !this.fallbackInput) { return; }
        this.fallback.hidden = false;
        this.fallbackInput.value = start || '';
        this.fallbackInput.addEventListener('input', function () {
            self.write(self.fallbackInput.value, '');
        });
    };

    function boot() {
        document.querySelectorAll('.math-input-container').forEach(function (root) {
            if (root._miInput) { return; }
            try {
                root._miInput = new MathInput(root);
                root._miInput.init();
            } catch (e) {
                console.error('[math_input] failed to start', e);
            }
        });
    }

    window.PotatoMathInput = {MathInput: MathInput, loadMathLive: loadMathLive, boot: boot};
    if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', boot); }
    else { boot(); }
})();
