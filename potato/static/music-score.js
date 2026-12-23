/*
 * music_score: select notes in an engraved score and label the selection.
 *
 * The answer is one JSON value in the container's .annotation-data-input:
 *   {annotations: [{id, label, comment, elements: [xml:id...],
 *                   measures: ["7", "8"], start_ms, end_ms}], next_id: n}
 * elements are in time order. start_ms/end_ms are the first and last onset
 * at the score's own tempo. A score that cannot be read is stored as
 * {annotations: [], unreadable: "..."}.
 *
 * Verovio (LGPL-3.0) engraves the score. It is not shipped with Potato: the
 * server passes the URL of the copy `potato vendor fetch verovio` installed,
 * and this script loads it once per page. Everything the page needs later
 * (the SVG, onsets and offsets, measure and staff numbers) is read once at
 * render time, so several scores can share one toolkit.
 *
 * Mouse: click a note to select it, Shift-click to select every note from
 * the first one to this one on the staves between them, Ctrl- or Cmd-click
 * to add or remove one note, double-click to play from it. Keyboard, with
 * the score focused: the arrows move between notes (Shift extends), Space
 * adds or removes the note, M selects its measure, 1-9 apply a label, Enter
 * plays from the note and Escape clears the selection.
 */
(function () {
    'use strict';

    var loading = null;
    var toolkit = null;
    var READY_TIMEOUT_MS = 20000;
    var SVG_NS = 'http://www.w3.org/2000/svg';

    function withPrefix(url) {
        return window.potatoUrl ? window.potatoUrl(url) : url;
    }

    /* Load the toolkit script once and resolve when its WebAssembly runtime
       is up. The runtime announces that through onRuntimeInitialized, which
       is set as soon as the script has run: compiling the 6 MB module takes
       far longer than reaching the load event. A slow probe covers a runtime
       that came up first anyway. */
    function loadVerovio(url) {
        if (toolkit) { return Promise.resolve(toolkit); }
        if (loading) { return loading; }
        loading = new Promise(function (resolve, reject) {
            var done = false;
            function ready() {
                if (done) { return; }
                try {
                    toolkit = new window.verovio.toolkit();
                    done = true;
                    resolve(toolkit);
                } catch (e) {
                    done = true;
                    reject(e);
                }
            }
            var s = document.createElement('script');
            s.src = withPrefix(url);
            s.async = true;
            s.onload = function () {
                if (!window.verovio || !window.verovio.module) { done = true; reject(new Error('verovio did not load')); return; }
                window.verovio.module.onRuntimeInitialized = ready;
                setTimeout(function () {
                    if (done) { return; }
                    // Either the runtime came up before the hook was set, or
                    // it never will: the constructor tells them apart.
                    ready();
                }, READY_TIMEOUT_MS);
            };
            s.onerror = function () { done = true; reject(new Error('could not load ' + url)); };
            document.head.appendChild(s);
        }).catch(function (e) { loading = null; throw e; });
        return loading;
    }

    function fetchItem() {
        var url = withPrefix('/api/instance_data');
        return fetch(url, {credentials: 'same-origin'}).then(function (r) {
            if (!r.ok) { throw new Error('instance data ' + r.status); }
            return r.json();
        });
    }

    /* CSS that makes the browser fetch: url() to anything but a fragment in
       this document, image-set() and @import. Verovio copies a score's colour
       attributes (MEI @color, MusicXML color) into presentation attributes as
       they are, so `color="url(https://...)"` in a score became a request
       from the annotator's browser. */
    var FETCHING_CSS = /url\s*\(\s*['"]?\s*(?!#)|image-set\s*\(|@import/i;

    /* Verovio writes its own SVG, but text and attributes from the score
       (titles, lyrics, names, colours) end up in it, so it goes through a
       parser and loses anything that could run or fetch: scripts, foreign
       objects, images, event handlers, links that leave the document, and
       CSS that loads a URL. */
    function cleanSvg(text) {
        var doc = new DOMParser().parseFromString(text, 'image/svg+xml');
        var root = doc.documentElement;
        if (!root || root.nodeName.toLowerCase() !== 'svg' || doc.getElementsByTagName('parsererror').length) {
            return null;
        }
        Array.prototype.slice.call(root.querySelectorAll('script, foreignObject, iframe, image, a'))
            .forEach(function (el) {
                if (el.nodeName.toLowerCase() === 'a') {
                    while (el.firstChild) { el.parentNode.insertBefore(el.firstChild, el); }
                }
                el.parentNode.removeChild(el);
            });
        // Verovio's own stylesheet loads nothing; one that would is not its.
        Array.prototype.slice.call(root.querySelectorAll('style')).forEach(function (el) {
            if (FETCHING_CSS.test(el.textContent || '')) { el.parentNode.removeChild(el); }
        });
        var all = root.querySelectorAll('*');
        [root].concat(Array.prototype.slice.call(all)).forEach(function (el) {
            Array.prototype.slice.call(el.attributes).forEach(function (a) {
                var n = (a.localName || a.name).toLowerCase();
                if (n.indexOf('on') === 0) { el.removeAttributeNode(a); return; }
                // By local name, so any prefix bound to XLink is caught.
                if (n === 'href' && a.value.trim().charAt(0) !== '#') { el.removeAttributeNode(a); return; }
                if (FETCHING_CSS.test(a.value)) { el.removeAttributeNode(a); }
            });
        });
        return document.importNode(root, true);
    }

    /* A URL an <audio> element may play: http(s), or a path on this server. */
    function safeAudioUrl(raw) {
        if (typeof raw !== 'string') { return ''; }
        var u = raw.trim();
        if (/^https?:\/\//i.test(u)) { return u; }
        if (/^[a-z][a-z0-9+.-]*:/i.test(u) || u.indexOf('//') === 0) { return ''; }
        return u;
    }

    /* Onsets and offsets (ms) by note id, from Verovio's timemap. */
    function readTimemap(map) {
        var onset = Object.create(null), offset = Object.create(null);
        (map || []).forEach(function (e) {
            (e.on || []).forEach(function (id) { if (!(id in onset)) { onset[id] = e.tstamp; } });
            (e.off || []).forEach(function (id) { offset[id] = e.tstamp; });
        });
        return {onset: onset, offset: offset};
    }

    /* A transparent box over a notehead, a little larger than it. SVG
       hit-tests painted pixels only, so the hollow middle of a half or whole
       note would not take a click without it. */
    function addHitArea(g) {
        var head = g.querySelector('.notehead') || g, b;
        try { b = head.getBBox(); } catch (e) { return; }
        if (!b || !b.width) { return; }
        var pad = b.width * 0.35;
        var r = document.createElementNS(SVG_NS, 'rect');
        r.setAttribute('class', 'ms-hit');
        r.setAttribute('x', String(b.x - pad));
        r.setAttribute('y', String(b.y - pad));
        r.setAttribute('width', String(b.width + 2 * pad));
        r.setAttribute('height', String(b.height + 2 * pad));
        // Inline, because Verovio's own stylesheet strokes every rect by id
        // (#<score> rect {stroke: currentColor}), which outranks a class.
        r.setAttribute('style', 'stroke: var(--ms-hit-stroke, none); fill: var(--ms-hit-fill, transparent)');
        g.insertBefore(r, g.firstChild);
    }

    function Score(root) {
        this.root = root;
        this.cfg = {};
        try { this.cfg = JSON.parse(root.getAttribute('data-ms-config') || '{}'); } catch (e) { this.cfg = {}; }
        this.t = this.cfg.texts || {};
        this.labels = this.cfg.labels || [];
        this.color = Object.create(null);
        this.labels.forEach(function (l) { this.color[l.name] = l.color; }, this);
        this.input = root.querySelector('.annotation-data-input');
        this.stage = root.querySelector('.ms-stage');
        this.palette = root.querySelector('.ms-palette');
        this.status = root.querySelector('.ms-status');
        this.selLine = root.querySelector('.ms-selection');
        this.list = root.querySelector('.ms-list');
        this.audioBox = root.querySelector('.ms-audio');
        this.answer = {annotations: [], next_id: 1};
        this.notes = [];             // ids in time order
        this.info = Object.create(null);  // id -> {onset, offset, measure, staff, pitch, index}
        this.selected = [];          // ids
        this.anchor = null;          // id a Shift-extension starts from
        this.cursor = null;          // id the keyboard is on
        this.audio = null;
        this.data = null;            // score text
        this.width = 0;
    }

    Score.prototype.say = function (text) { if (this.status) { this.status.textContent = text || ''; } };

    Score.prototype.restore = function () {
        var h = this.input;
        if (!h || !h.value) { return; }
        if (h.getAttribute('data-server-set') !== 'true' && h.getAttribute('data-modified') !== 'true') { return; }
        try {
            var a = JSON.parse(h.value), top = 0, self = this;
            this.storedUnreadable = !!(a && a.unreadable);
            (a && Array.isArray(a.annotations) ? a.annotations : []).forEach(function (r) {
                if (!r || !r.id || !Array.isArray(r.elements)) { return; }
                self.answer.annotations.push({
                    id: String(r.id), label: String(r.label || ''), comment: String(r.comment || ''),
                    elements: r.elements.map(String),
                    measures: Array.isArray(r.measures) ? r.measures.map(String) : [],
                    start_ms: typeof r.start_ms === 'number' ? r.start_ms : null,
                    end_ms: typeof r.end_ms === 'number' ? r.end_ms : null
                });
                var m = /^mus-(\d+)$/.exec(String(r.id));
                if (m) { top = Math.max(top, parseInt(m[1], 10)); }
            });
            var next = parseInt(a && a.next_id, 10);
            this.answer.next_id = Math.max(isFinite(next) ? next : 1, top + 1);
        } catch (e) { console.error('[music_score] stored answer unreadable', e); }
    };

    Score.prototype.write = function (extra) {
        var h = this.input;
        if (!h) { return; }
        h.value = JSON.stringify(Object.assign({annotations: this.answer.annotations,
                                                next_id: this.answer.next_id}, extra || {}));
        h.setAttribute('data-modified', 'true');
        h.dispatchEvent(new Event('change', {bubbles: true}));
        h.dispatchEvent(new Event('input', {bubbles: true}));
    };

    Score.prototype.init = function () {
        var self = this;
        this.restore();
        this.renderPalette();
        this.renderList();
        this.root.addEventListener('click', function (e) {
            var b = e.target.closest && e.target.closest('[data-ms-action], [data-ms-label]');
            if (!b || !self.root.contains(b)) { return; }
            if (b.hasAttribute('data-ms-label')) { self.apply(b.getAttribute('data-ms-label')); return; }
            var a = b.getAttribute('data-ms-action');
            if (a === 'measure') { self.selectMeasure(self.cursor || self.selected[self.selected.length - 1]); }
            if (a === 'clear') { self.setSelection([]); }
        });
        // Shift-click would otherwise also select the score's text.
        this.stage.addEventListener('mousedown', function (e) {
            if (e.shiftKey || e.ctrlKey || e.metaKey || e.detail > 1) { e.preventDefault(); }
        });
        this.stage.addEventListener('click', function (e) { self.noteClick(e); });
        this.stage.addEventListener('dblclick', function (e) {
            var g = e.target.closest && e.target.closest('g.note');
            if (g && self.info[g.id]) { self.playFrom(g.id); }
        });
        this.stage.addEventListener('keydown', function (e) { self.key(e); });
        if (!this.cfg.toolkit) {
            this.fail(this.t.not_installed || 'Verovio is not installed on this server.');
            return;
        }
        Promise.all([loadVerovio(this.cfg.toolkit), fetchItem()]).then(function (res) {
            var item = res[1] || {};
            var data = item[self.cfg.scoreField || 'score'];
            if (typeof data !== 'string' || !data.trim()) { self.unreadable('no_score'); return; }
            self.data = data;
            if (!self.render()) { self.unreadable('verovio_could_not_read'); return; }
            if (self.storedUnreadable) { self.write(); }
            self.setupAudio(item[self.cfg.audioField]);
            self.paint();
            self.renderList();
            var resizeTimer = null;
            window.addEventListener('resize', function () {
                clearTimeout(resizeTimer);
                resizeTimer = setTimeout(function () {
                    var w = self.stage.clientWidth;
                    if (Math.abs(w - self.width) > 40) { self.render(); self.paint(); }
                }, 250);
            });
        }).catch(function (err) {
            // The library or the item failed to load: say so and store
            // nothing. Only a score Verovio cannot read is recorded.
            console.error('[music_score]', err);
            self.fail(self.t.load_failed || 'The score viewer could not load. Reload the page to try again.');
        });
    };

    Score.prototype.fail = function (text) {
        this.stage.textContent = '';
        var p = document.createElement('p');
        p.className = 'ms-loading';
        p.setAttribute('role', 'alert');
        p.textContent = text;
        this.stage.appendChild(p);
        this.say(text);
    };

    Score.prototype.unreadable = function (why) {
        this.stage.textContent = '';
        var p = document.createElement('p');
        p.className = 'ms-loading';
        p.textContent = this.t.unreadable || 'This item has no score that can be read.';
        this.stage.appendChild(p);
        this.say(p.textContent);
        if (!this.answer.annotations.length) { this.write({unreadable: why}); }
    };

    /* Engrave the score at the stage's width and read what the page needs
       from it. False when Verovio cannot read the text. */
    Score.prototype.render = function () {
        var tk = toolkit, scale = this.cfg.scale || 40;
        this.width = this.stage.clientWidth || 800;
        tk.setOptions({
            scale: scale,
            pageWidth: Math.max(600, Math.round((this.width - 16) * 100 / scale)),
            adjustPageHeight: true,
            breaks: 'auto',
            footer: 'none',
            xmlIdChecksum: true,
            svgAdditionalAttribute: ['measure@n', 'staff@n', 'note@pname', 'note@oct', 'note@accid'],
            inputFrom: 'auto'
        });
        if (!tk.loadData(this.data)) { return false; }
        var pages = tk.getPageCount();
        if (!pages) { return false; }
        var times = readTimemap(tk.renderToTimemap({includeMeasures: true}));
        this.stage.textContent = '';
        for (var p = 1; p <= pages; p++) {
            var svg = cleanSvg(tk.renderToSVG(p));
            if (!svg) { return false; }
            svg.setAttribute('class', 'ms-page');
            svg.setAttribute('aria-hidden', 'true');
            this.stage.appendChild(svg);
        }
        var self = this, dom = Array.prototype.slice.call(this.stage.querySelectorAll('g.note'));
        if (!dom.length) { return false; }
        dom.forEach(addHitArea);
        this.info = Object.create(null);
        // A measure's number is its @n; a score that does not number its
        // measures (ABC, Plaine & Easie) gets them counted from 1.
        var counted = Object.create(null);
        Array.prototype.forEach.call(this.stage.querySelectorAll('g.measure'), function (m, i) {
            counted[m.id] = m.getAttribute('data-n') || String(i + 1);
        });
        var last = 0;
        dom.forEach(function (g, i) {
            var on = g.id in times.onset ? times.onset[g.id] : last;
            last = on;
            var measure = g.closest('g.measure'), staff = g.closest('g.staff');
            self.info[g.id] = {
                onset: on,
                offset: g.id in times.offset ? times.offset[g.id] : on,
                measure: measure ? (counted[measure.id] || '') : '',
                measureId: measure ? measure.id : '',
                staff: staff ? (parseInt(staff.getAttribute('data-n'), 10) || 1) : 1,
                pitch: self.pitchName(g),
                dom: i
            };
        });
        this.notes = dom.map(function (g) { return g.id; }).sort(function (a, b) {
            return self.info[a].onset - self.info[b].onset || self.info[a].staff - self.info[b].staff
                || self.info[a].dom - self.info[b].dom;
        });
        this.notes.forEach(function (id, i) { self.info[id].index = i; });
        // Notes a stored answer names that this rendering does not have.
        this.selected = this.selected.filter(function (id) { return id in self.info; });
        if (this.cursor && !(this.cursor in this.info)) { this.cursor = null; }
        return true;
    };

    Score.prototype.pitchName = function (g) {
        var p = (g.getAttribute('data-pname') || '').toUpperCase();
        if (!p) { return ''; }
        var acc = {s: '♯', f: '♭', ss: '𝄪', ff: '𝄫', n: '♮'}[g.getAttribute('data-accid') || ''] || '';
        return p + acc + (g.getAttribute('data-oct') || '');
    };

    Score.prototype.note = function (id) {
        return id ? this.stage.querySelector('g.note[id="' + (window.CSS && CSS.escape ? CSS.escape(id) : id) + '"]') : null;
    };

    Score.prototype.describeNote = function (id) {
        var i = this.info[id];
        if (!i) { return id; }
        var m = this.t.measure || 'm.';
        return (i.pitch ? i.pitch + ', ' : '') + m + ' ' + (i.measure || '?');
    };

    /* "m. 7–8, 3 notes" for a set of ids. */
    Score.prototype.describe = function (ids, measures) {
        var self = this, ms = measures && measures.length ? measures : this.measuresOf(ids);
        var where = ms.length ? (this.t.measure || 'm.') + ' ' + (ms.length > 1 ? ms[0] + '–' + ms[ms.length - 1] : ms[0]) : '';
        var count = ids.length === 1 ? this.describeNote(ids[0]) : ids.length + ' ' + (this.t.notes || 'notes');
        if (ids.length === 1 && self.info[ids[0]]) { return count; }
        return where ? where + ', ' + count : count;
    };

    Score.prototype.measuresOf = function (ids) {
        var seen = [], self = this;
        ids.forEach(function (id) {
            var m = self.info[id] && self.info[id].measure;
            if (m && seen.indexOf(m) < 0) { seen.push(m); }
        });
        return seen;
    };

    Score.prototype.setSelection = function (ids, anchor) {
        var self = this;
        this.selected = ids.filter(function (id) { return id in self.info; }).sort(function (a, b) {
            return self.info[a].index - self.info[b].index;
        });
        if (anchor !== undefined) { this.anchor = anchor; }
        if (!this.selected.length) { this.anchor = null; }
        this.paint();
        if (this.selLine) {
            this.selLine.textContent = this.selected.length
                ? (this.t.selection || 'Selected') + ': ' + this.describe(this.selected)
                : (this.t.selection_none || 'No notes selected.');
        }
    };

    /* Every note from a to b in time, on the staves from a's to b's. */
    Score.prototype.rangeBetween = function (a, b) {
        var ia = this.info[a], ib = this.info[b];
        if (!ia || !ib) { return [b]; }
        var t0 = Math.min(ia.onset, ib.onset), t1 = Math.max(ia.onset, ib.onset);
        var s0 = Math.min(ia.staff, ib.staff), s1 = Math.max(ia.staff, ib.staff);
        var self = this;
        return this.notes.filter(function (id) {
            var i = self.info[id];
            return i.onset >= t0 && i.onset <= t1 && i.staff >= s0 && i.staff <= s1;
        });
    };

    Score.prototype.noteClick = function (e) {
        var g = e.target.closest && e.target.closest('g.note');
        if (!g || !(g.id in this.info)) { return; }
        var id = g.id;
        if (e.shiftKey && this.anchor) {
            this.setSelection(this.rangeBetween(this.anchor, id));
        } else if (e.ctrlKey || e.metaKey) {
            var i = this.selected.indexOf(id);
            var next = this.selected.slice();
            if (i >= 0) { next.splice(i, 1); } else { next.push(id); }
            this.setSelection(next, id);
        } else {
            this.setSelection([id], id);
        }
        this.cursor = id;
        this.paint();
        // A click does not move focus into an SVG: keep the keys working.
        if (document.activeElement !== this.stage) { this.stage.focus({preventScroll: true}); }
    };

    Score.prototype.selectMeasure = function (id) {
        var i = id && this.info[id];
        if (!i) { this.say(this.t.selection_none || 'No notes selected.'); return; }
        var self = this;
        this.setSelection(this.notes.filter(function (n) { return self.info[n].measureId === i.measureId; }), id);
    };

    /* The next note from the cursor: in time on its staff (left/right), or
       the nearest onset on the next staff up or down. */
    Score.prototype.step = function (dir) {
        var self = this;
        if (!this.notes.length) { return null; }
        var cur = this.info[this.cursor];
        if (!cur) { return this.notes[0]; }
        if (dir === 'left' || dir === 'right') {
            var same = this.notes.filter(function (n) { return self.info[n].staff === cur.staff; });
            var k = same.indexOf(this.cursor) + (dir === 'right' ? 1 : -1);
            return same[Math.max(0, Math.min(same.length - 1, k))];
        }
        // up/down: first the other notes of a chord at this onset on this
        // staff, then the staff above or below.
        var chord = this.notes.filter(function (n) {
            return self.info[n].staff === cur.staff && self.info[n].onset === cur.onset;
        });
        var c = chord.indexOf(this.cursor) + (dir === 'down' ? 1 : -1);
        if (c >= 0 && c < chord.length) { return chord[c]; }
        var staves = [];
        this.notes.forEach(function (n) { if (staves.indexOf(self.info[n].staff) < 0) { staves.push(self.info[n].staff); } });
        staves.sort(function (a, b) { return a - b; });
        var target = staves[staves.indexOf(cur.staff) + (dir === 'down' ? 1 : -1)];
        if (target === undefined) { return this.cursor; }
        var best = null;
        this.notes.forEach(function (n) {
            var i = self.info[n];
            if (i.staff !== target) { return; }
            if (best === null || Math.abs(i.onset - cur.onset) < Math.abs(self.info[best].onset - cur.onset)) { best = n; }
        });
        return best || this.cursor;
    };

    Score.prototype.key = function (e) {
        if (e.ctrlKey || e.metaKey || e.altKey) { return; }
        if (!this.notes.length) { return; }
        var dirs = {ArrowLeft: 'left', ArrowRight: 'right', ArrowUp: 'up', ArrowDown: 'down'};
        var handled = true;
        if (dirs[e.key]) {
            var next = this.step(dirs[e.key]);
            var from = this.cursor;
            this.cursor = next;
            if (e.shiftKey) {
                // The first Shift+arrow starts the range at the note it left.
                if (!this.anchor || !this.selected.length) { this.anchor = from || next; }
                this.setSelection(this.rangeBetween(this.anchor, next));
            } else {
                this.paint();
            }
            this.reveal(next);
            this.say(this.describeNote(next));
        } else if (e.key === ' ' || e.key === 'Spacebar') {
            if (!this.cursor) { this.cursor = this.notes[0]; }
            var i = this.selected.indexOf(this.cursor);
            var sel = this.selected.slice();
            if (i >= 0) { sel.splice(i, 1); } else { sel.push(this.cursor); }
            this.setSelection(sel, this.cursor);
        } else if (e.key === 'm' || e.key === 'M') {
            this.selectMeasure(this.cursor || this.notes[0]);
        } else if (/^[1-9]$/.test(e.key) && this.labels[parseInt(e.key, 10) - 1]) {
            this.apply(this.labels[parseInt(e.key, 10) - 1].name);
        } else if (e.key === 'Escape') {
            if (!this.selected.length) { return; }
            this.setSelection([]);
        } else if (e.key === 'Enter') {
            if (!this.audio || !this.cursor) { return; }
            this.playFrom(this.cursor);
        } else {
            handled = false;
        }
        if (handled) {
            // Not a label shortcut or the page's previous/next item either.
            e.preventDefault();
            e.stopPropagation();
        }
    };

    Score.prototype.reveal = function (id) {
        var g = this.note(id);
        if (g && g.scrollIntoView) { g.scrollIntoView({block: 'nearest', inline: 'nearest'}); }
    };

    Score.prototype.apply = function (label) {
        if (!this.selected.length) {
            this.say(this.t.selection_none || 'No notes selected.');
            return;
        }
        var self = this, ids = this.selected.slice();
        var onsets = ids.map(function (id) { return self.info[id].onset; });
        var a = {
            id: 'mus-' + this.answer.next_id,
            label: label,
            comment: '',
            elements: ids,
            measures: this.measuresOf(ids),
            start_ms: Math.min.apply(null, onsets),
            end_ms: Math.max.apply(null, onsets)
        };
        this.answer.next_id += 1;
        this.answer.annotations.push(a);
        this.write();
        this.setSelection([]);
        this.renderList();
        this.say((this.t.added || 'Added') + ': ' + label + ', ' + this.describe(ids, a.measures));
    };

    Score.prototype.paint = function () {
        var self = this;
        if (!this.stage) { return; }
        Array.prototype.forEach.call(this.stage.querySelectorAll('g.note.ms-labelled, g.note.ms-sel, g.note.ms-cursor'),
            function (g) {
                g.classList.remove('ms-labelled', 'ms-sel', 'ms-cursor');
                g.style.removeProperty('--ms-label');
            });
        this.answer.annotations.forEach(function (a) {
            var c = self.color[a.label];
            if (!c) { return; }
            a.elements.forEach(function (id) {
                var g = self.note(id);
                if (g) { g.classList.add('ms-labelled'); g.style.setProperty('--ms-label', c); }
            });
        });
        this.selected.forEach(function (id) { var g = self.note(id); if (g) { g.classList.add('ms-sel'); } });
        var cur = this.note(this.cursor);
        if (cur) { cur.classList.add('ms-cursor'); }
    };

    Score.prototype.renderPalette = function () {
        var self = this, box = this.palette;
        if (!box) { return; }
        box.textContent = '';
        this.labels.forEach(function (l, i) {
            var b = document.createElement('button');
            b.type = 'button';
            b.className = 'ms-btn ms-label-btn';
            b.setAttribute('data-ms-label', l.name);
            var sw = document.createElement('span');
            sw.className = 'ms-swatch';
            sw.style.background = l.color;
            sw.setAttribute('aria-hidden', 'true');
            b.appendChild(sw);
            var txt = document.createElement('span');
            txt.textContent = l.name;
            b.appendChild(txt);
            if (i < 9) {
                var k = document.createElement('kbd');
                k.textContent = String(i + 1);
                b.appendChild(k);
            }
            b.title = (self.t.applied || 'Label the selection') + ': ' + l.name;
            box.appendChild(b);
        });
    };

    Score.prototype.renderList = function () {
        var self = this, list = this.list;
        if (!list) { return; }
        list.textContent = '';
        var items = this.answer.annotations.slice().sort(function (x, y) {
            return (x.start_ms || 0) - (y.start_ms || 0);
        });
        if (!items.length) {
            var p = document.createElement('p');
            p.className = 'ms-empty';
            p.textContent = this.t.none_yet || 'No labelled selections yet.';
            list.appendChild(p);
            return;
        }
        var table = document.createElement('table');
        table.className = 'ms-table';
        items.forEach(function (a) {
            var where = self.describe(a.elements, a.measures);
            var tr = document.createElement('tr');
            var th = document.createElement('th');
            th.scope = 'row';
            var sw = document.createElement('span');
            sw.className = 'ms-swatch';
            sw.style.background = self.color[a.label] || '#999';
            sw.setAttribute('aria-hidden', 'true');
            th.appendChild(sw);
            th.appendChild(document.createTextNode(where));
            var td = document.createElement('td');
            var sel = document.createElement('select');
            sel.className = 'ms-select';
            sel.setAttribute('aria-label', (self.t.labels || 'Label') + ': ' + where);
            var known = false;
            self.labels.forEach(function (l) {
                var o = document.createElement('option');
                o.value = l.name;
                o.textContent = l.name;
                if (l.name === a.label) { known = true; }
                sel.appendChild(o);
            });
            if (!known) {
                var o = document.createElement('option');
                o.value = a.label;
                o.textContent = a.label || (self.t.unlabeled || 'No label');
                sel.insertBefore(o, sel.firstChild);
            }
            sel.value = a.label;
            sel.addEventListener('change', function () {
                a.label = sel.value; self.write(); self.paint(); self.renderList();
            });
            td.appendChild(sel);
            if (self.cfg.allowComment) {
                var c = document.createElement('input');
                c.type = 'text';
                c.className = 'ms-comment';
                c.value = a.comment || '';
                c.placeholder = self.cfg.commentLabel || 'Comment';
                c.setAttribute('aria-label', (self.cfg.commentLabel || 'Comment') + ': ' + where);
                c.maxLength = 500;
                c.addEventListener('input', function () { a.comment = c.value; self.write(); });
                td.appendChild(c);
            }
            var show = document.createElement('button');
            show.type = 'button';
            show.className = 'ms-btn';
            show.textContent = self.t.show || 'Show';
            show.setAttribute('aria-label', (self.t.show || 'Show') + ': ' + where);
            show.addEventListener('click', function () {
                self.setSelection(a.elements.slice(), a.elements[0]);
                self.cursor = a.elements[0] in self.info ? a.elements[0] : self.cursor;
                self.paint();
                self.reveal(a.elements[0]);
            });
            td.appendChild(show);
            var del = document.createElement('button');
            del.type = 'button';
            del.className = 'ms-btn';
            del.textContent = self.t.delete || 'Delete';
            del.setAttribute('aria-label', (self.t.delete || 'Delete') + ': ' + where);
            del.addEventListener('click', function () {
                self.answer.annotations = self.answer.annotations.filter(function (x) { return x.id !== a.id; });
                self.write();
                self.paint();
                self.renderList();
            });
            td.appendChild(del);
            tr.appendChild(th);
            tr.appendChild(td);
            table.appendChild(tr);
        });
        list.appendChild(table);
    };

    Score.prototype.setupAudio = function (raw) {
        var url = safeAudioUrl(raw);
        if (!url || !this.audioBox) { return; }
        var self = this, a = document.createElement('audio');
        a.controls = true;
        a.preload = 'metadata';
        a.src = url;
        a.setAttribute('aria-label', this.t.audio || 'Recording');
        this.audioBox.appendChild(a);
        this.audioBox.hidden = false;
        this.audio = a;
        var frame = null;
        function tick() {
            self.markPlaying(a.currentTime * 1000);
            frame = a.paused ? null : requestAnimationFrame(tick);
        }
        a.addEventListener('play', function () { if (!frame) { frame = requestAnimationFrame(tick); } });
        a.addEventListener('seeked', function () { self.markPlaying(a.currentTime * 1000); });
        a.addEventListener('pause', function () { self.markPlaying(a.currentTime * 1000); });
        a.addEventListener('ended', function () { self.markPlaying(-1); });
    };

    Score.prototype.markPlaying = function (ms) {
        var self = this;
        Array.prototype.forEach.call(this.stage.querySelectorAll('g.note.ms-playing'),
            function (g) { g.classList.remove('ms-playing'); });
        if (ms < 0) { return; }
        this.notes.forEach(function (id) {
            var i = self.info[id];
            if (i.onset <= ms && ms < i.offset) {
                var g = self.note(id);
                if (g) { g.classList.add('ms-playing'); }
            }
        });
    };

    Score.prototype.playFrom = function (id) {
        if (!this.audio || !this.info[id]) { return; }
        this.audio.currentTime = this.info[id].onset / 1000;
        var p = this.audio.play();
        if (p && p.catch) { p.catch(function () { /* autoplay refused; the seek still stands */ }); }
    };

    function boot() {
        document.querySelectorAll('.music-score-container').forEach(function (root) {
            if (root._msScore) { return; }
            try {
                root._msScore = new Score(root);
                root._msScore.init();
            } catch (e) {
                console.error('[music_score] failed to start', e);
            }
        });
    }

    window.PotatoMusicScore = {Score: Score, boot: boot};
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = {readTimemap: readTimemap, safeAudioUrl: safeAudioUrl, cleanSvg: cleanSvg};
    }
    if (typeof document !== 'undefined') {
        if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', boot); }
        else { boot(); }
    }
})();
