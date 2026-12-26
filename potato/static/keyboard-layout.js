/**
 * Shortcuts on keyboard layouts that do not type Latin letters.
 *
 * Shortcuts across Potato compare KeyboardEvent.key with a Latin letter or a
 * digit: "1" for a label, "b" for the box tool, "n" for the next item. On a
 * Russian, Ukrainian, Hebrew, Arabic, Persian, Greek, Georgian or Korean
 * layout the same physical key reports "ф", "ש", "ش", "α" or "ㅁ", so none of
 * those shortcuts fire. A Czech or Slovak layout does the same to the digit
 * row ("ě" where "2" is printed on a US keyboard).
 *
 * This listener runs before every other key listener on the page and, when a
 * layout produced a single non-ASCII character on a letter or digit key,
 * rewrites `key` on the event to the character that key types on a US layout
 * (taken from KeyboardEvent.code, which names the physical key). Shift is
 * kept: Shift+"ф" becomes "A". The layout's own character stays on
 * `event.layoutKey`.
 *
 * On AZERTY, four keys of the digit row type é, è, ç and à, so they now
 * also give 2, 7, 9 and 0 without Shift; the other six type ASCII and are
 * unchanged.
 *
 * Left alone:
 * - every key that already types ASCII, so AZERTY, QWERTZ and Dvorak users
 *   keep the letters printed on their keys;
 * - keys pressed in a text field, select or editor (typing is untouched);
 * - a key the page binds, through data-key or in window.potatoBoundKeys (the
 *   keys every scheme on the page configures), so a project that sets a
 *   label's shortcut to "ф" keeps it;
 * - key combinations with Ctrl, Alt or Meta, which are browser and system
 *   shortcuts rather than ours.
 */
(function () {
    'use strict';
    if (typeof window === 'undefined' || window.__potatoLayoutKeys) return;
    window.__potatoLayoutKeys = true;

    var PHYSICAL = /^(?:Key([A-Z])|Digit([0-9]))$/;

    function isEditable(el) {
        if (!el || !el.tagName) return false;
        if (el.isContentEditable
                || (el.closest && el.closest('[contenteditable]:not([contenteditable="false"])'))) {
            return true;
        }
        var tag = el.tagName;
        if (tag === 'TEXTAREA' || tag === 'SELECT' || tag === 'MATH-FIELD') return true;
        if (tag === 'INPUT') {
            var type = (el.getAttribute('type') || 'text').toLowerCase();
            return type !== 'radio' && type !== 'checkbox' && type !== 'range'
                && type !== 'button' && type !== 'submit' && type !== 'reset';
        }
        return false;
    }

    function boundOnPage(key) {
        var lower = key.toLowerCase();
        // Every key the page's schemes configure (front_end.bound_keys_script):
        // many widgets read theirs from config, not from a data-key.
        var listed = window.potatoBoundKeys;
        if (Array.isArray(listed)) {
            for (var j = 0; j < listed.length; j++) {
                var k = String(listed[j]);
                if (k === key || k.toLowerCase() === lower) return true;
            }
        }
        var nodes = document.querySelectorAll('[data-key]');
        for (var i = 0; i < nodes.length; i++) {
            var bound = nodes[i].getAttribute('data-key');
            if (bound === key || (bound && bound.toLowerCase() === lower)) return true;
        }
        return false;
    }

    /**
     * The US-layout character for a key event, or null when the event should
     * keep its own key.
     */
    function latinKey(e) {
        var key = e.key;
        // One character outside ASCII. Named keys ("Enter", "Dead",
        // "Process" while an IME composes) and every ASCII character pass.
        if (typeof key !== 'string' || !key || key.codePointAt(0) < 0x80
                || key.length > (key.codePointAt(0) > 0xFFFF ? 2 : 1)) {
            return null;
        }
        var m = PHYSICAL.exec(e.code || '');
        if (!m) return null;
        if (e.ctrlKey || e.altKey || e.metaKey || e.isComposing) return null;
        if (isEditable(e.target) || isEditable(document.activeElement)) return null;
        if (boundOnPage(key)) return null;
        if (m[2] !== undefined) return m[2];
        return e.shiftKey ? m[1] : m[1].toLowerCase();
    }

    function rewrite(e) {
        var latin = latinKey(e);
        if (latin === null) return;
        try {
            Object.defineProperty(e, 'layoutKey', { value: e.key, configurable: true });
            Object.defineProperty(e, 'key', { value: latin, configurable: true });
        } catch (err) { /* a frozen event keeps its key */ }
    }

    window.addEventListener('keydown', rewrite, true);
    window.addEventListener('keyup', rewrite, true);
    window.addEventListener('keypress', rewrite, true);

    window.potatoLatinKey = latinKey;
})();
