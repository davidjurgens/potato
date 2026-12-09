/**
 * Where to look in long documents (decision_assist.where_to_look).
 *
 * Asks /api/where_to_look for the paragraphs of the current item most likely
 * to hold evidence for each configured scheme, and marks them with bars in a
 * strip beside the text. A line above the text says how many are marked and
 * how much of the document has been scrolled through; that share goes back to
 * the server when the annotation is saved. The marks are drawn outside the
 * text element, so span offsets and selections are untouched.
 *
 * window.POTATO_WHERE_TO_LOOK = {schemes: [...]}
 */
(function () {
    'use strict';

    const cfg = window.POTATO_WHERE_TO_LOOK;
    if (!cfg || !Array.isArray(cfg.schemes) || !cfg.schemes.length || window.potatoWhereToLook) return;

    let marks = [];          // [{scheme, index, range}]
    let seen = 0;            // largest share of the document scrolled through
    let strip = null;
    let meter = null;
    let scheduled = false;
    let generation = 0;      // a newer load makes an older one stop
    let observer = null;

    function visible(el) {
        return el && el.offsetParent !== null && el.getClientRects().length > 0;
    }

    function textRoot() {
        const text = document.getElementById('text-content');
        if (visible(text)) return text;
        const area = document.querySelector('.instance-area');
        return visible(area) ? area : null;
    }

    function currentId() {
        try {
            // eslint-disable-next-line no-undef
            return (typeof currentInstance !== 'undefined' && currentInstance) ? currentInstance.id : null;
        } catch (err) {
            return null;
        }
    }

    /** Text nodes under root (overlays left out), whitespace collapsed, with a
     *  map from each character of the collapsed text back to its node. */
    function flatten(root) {
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
            acceptNode(node) {
                return node.parentElement && node.parentElement.closest('#span-overlays, .wtl-ignore')
                    ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT;
            },
        });
        let flat = '';
        const map = [];
        let lastSpace = true;
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
            const value = node.nodeValue;
            for (let i = 0; i < value.length; i++) {
                const space = /\s/.test(value[i]);
                if (space && lastSpace) continue;
                flat += space ? ' ' : value[i];
                map.push([node, i]);
                lastSpace = space;
            }
        }
        return {flat, map};
    }

    function rangeFor(index, start, end) {
        const at = index.flat.indexOf(start);
        if (at < 0) return null;
        let stop = end ? index.flat.indexOf(end, at) : -1;
        stop = stop < 0 ? at + start.length : stop + end.length;
        const [startNode, startOffset] = index.map[at];
        const [endNode, endOffset] = index.map[Math.min(stop, index.map.length) - 1];
        const range = document.createRange();
        range.setStart(startNode, startOffset);
        range.setEnd(endNode, endOffset + 1);
        return range;
    }

    function ensureUi(root) {
        if (!strip) {
            strip = document.createElement('div');
            strip.className = 'wtl-strip';
            strip.setAttribute('aria-hidden', 'true');
            document.body.appendChild(strip);
        }
        if (!meter || !meter.isConnected) {
            meter = document.createElement('p');
            meter.className = 'wtl-meter wtl-ignore';
            meter.setAttribute('role', 'status');
            const host = root.closest('#instance-text') || root;
            host.parentNode.insertBefore(meter, host);
        }
    }

    function meterText() {
        const n = marks.length;
        return `${n} ${n === 1 ? 'paragraph is' : 'paragraphs are'} marked as likely `
            + `to hold evidence; unmarked text may too. Scrolled through: ${Math.round(seen * 100)}%.`;
    }

    function draw() {
        scheduled = false;
        const root = textRoot();
        if (!strip || !root || !marks.length) return;
        // Fill the meter before measuring: it sits above the text, and its
        // first fill moves the text down a line.
        if (meter && !meter.textContent) meter.textContent = meterText();
        const box = root.getBoundingClientRect();
        strip.style.top = `${box.top + window.scrollY}px`;
        strip.style.left = `${box.left + window.scrollX - 10}px`;
        strip.style.height = `${box.height}px`;
        strip.replaceChildren();
        for (const mark of marks) {
            const rect = mark.range.getBoundingClientRect();
            if (!rect.height) continue;
            const bar = document.createElement('span');
            bar.className = 'wtl-mark';
            bar.style.top = `${rect.top - box.top}px`;
            bar.style.height = `${rect.height}px`;
            strip.appendChild(bar);
        }
        // Share of the document that has been on screen.
        const bottom = Math.min(window.innerHeight, box.bottom) - box.top;
        let share = box.height ? bottom / box.height : 1;
        if (root.scrollHeight > root.clientHeight + 4) {
            share = (root.scrollTop + root.clientHeight) / root.scrollHeight;
        }
        seen = Math.max(seen, Math.max(0, Math.min(1, share)));
        if (meter) meter.textContent = meterText();
    }

    function schedule() {
        if (scheduled) return;
        scheduled = true;
        requestAnimationFrame(draw);
    }

    function clear() {
        marks = [];
        seen = 0;
        if (strip) strip.replaceChildren();
        if (meter) { meter.remove(); meter = null; }
    }

    async function load() {
        const mine = ++generation;
        clear();
        const root = textRoot();
        if (!root) return;
        const found = [];
        for (const scheme of cfg.schemes) {
            try {
                const response = await fetch(`/api/where_to_look?scheme=${encodeURIComponent(scheme)}`,
                                             {credentials: 'same-origin'});
                if (!response.ok) continue;
                const data = await response.json();
                (data.marks || []).forEach(m => found.push({scheme, ...m}));
            } catch (err) {
                /* no strip */
            }
        }
        if (mine !== generation || !found.length) return;
        const index = flatten(root);
        const seenIndex = new Set();
        for (const mark of found) {
            if (seenIndex.has(mark.index)) continue;
            const range = rangeFor(index, mark.snippet || '', mark.end || '');
            if (!range) continue;
            seenIndex.add(mark.index);
            marks.push({scheme: mark.scheme, index: mark.index, range});
        }
        if (!marks.length) return;
        ensureUi(root);
        draw();
        // Fonts, images and sidebars can move the text after this: follow it.
        if (window.ResizeObserver) {
            if (observer) observer.disconnect();
            observer = new ResizeObserver(schedule);
            observer.observe(root);
        }
    }

    function reportCoverage() {
        const id = currentId();
        if (!id || !marks.length) return;
        for (const scheme of new Set(marks.map(m => m.scheme))) {
            fetch('/api/where_to_look/coverage', {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                credentials: 'same-origin', keepalive: true,
                body: JSON.stringify({instance_id: id, scheme, coverage: seen}),
            }).catch(() => {});
        }
    }

    window.addEventListener('scroll', schedule, {passive: true, capture: true});
    window.addEventListener('resize', schedule);
    document.addEventListener('potato:instance-ready', load);
    document.addEventListener('potato:annotations-saved', reportCoverage);
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', load);
    else load();

    window.potatoWhereToLook = {load, draw, coverage: () => seen};

    const style = document.createElement('style');
    style.textContent = `
.wtl-strip { position: absolute; width: 6px; pointer-events: none; z-index: 5; }
.wtl-mark { position: absolute; left: 0; width: 4px; border-radius: 2px;
  background: var(--primary, #4f46e5); opacity: .7; }
.wtl-meter { margin: 0 0 var(--space-xs, .25rem); font-size: var(--text-dense, .875rem);
  color: var(--muted-foreground, #555); }
`;
    document.head.appendChild(style);
})();
