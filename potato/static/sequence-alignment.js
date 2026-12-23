/*
 * sequence_alignment: mark labelled regions on a multiple sequence alignment.
 *
 * The answer is one JSON value in the container's .annotation-data-input:
 *   {regions: [{id, rows: [i0, i1], sequences: [name0, name1],
 *               columns: [c0, c1], label}], next_id: n}
 * rows are 0-based, columns 1-based alignment columns, both ends included.
 * Ids are never reused for the item. An alignment that cannot be read is
 * stored as {regions: [], unreadable: "..."}.
 *
 * Nightingale's <nightingale-msa> (static/vendor/nightingale-msa-5.12.0, an
 * ES module) draws the alignment and the regions, as its "features". Two
 * residue clicks mark a region's opposite corners; the list under it adds,
 * relabels and deletes regions with menus. Long alignments are shown a
 * window of columns at a time, so residues stay readable.
 */
(function () {
    'use strict';

    var LIB = '/static/vendor/nightingale-msa-5.12.0/nightingale-msa.bundle.js';
    var MIN_TILE = 16;          // pixels per column at the narrowest
    var loading = null;

    function loadMsa() {
        if (window.customElements && customElements.get('nightingale-msa')) { return Promise.resolve(); }
        if (!loading) {
            // A dynamic import, since the bundle is an ES module.
            loading = import(LIB)
                .then(function () { return customElements.whenDefined('nightingale-msa'); })
                .catch(function (e) { loading = null; throw e; });
        }
        return loading;
    }

    function fetchItem() {
        var url = window.potatoUrl ? window.potatoUrl('/api/instance_data') : '/api/instance_data';
        return fetch(url, {credentials: 'same-origin'}).then(function (r) {
            if (!r.ok) { throw new Error('instance data ' + r.status); }
            return r.json();
        });
    }

    /* [{name, sequence}] from FASTA, Stockholm or a list, or null. Mirrors
       parse_alignment() in schemas/sequence_alignment.py. */
    function parseAlignment(raw) {
        if (Array.isArray(raw)) {
            var ok = raw.every(function (e) { return e && typeof e === 'object' && typeof e.sequence === 'string'; });
            if (!ok || !raw.length || !raw.some(function (e) { return e.sequence; })) { return null; }
            return raw.map(function (e, i) {
                return {name: String(e.name || 'seq' + (i + 1)), sequence: e.sequence};
            });
        }
        if (typeof raw !== 'string' || !raw.trim()) { return null; }
        var text = raw.replace(/^\ufeff/, '').replace(/\r\n/g, '\n').trim();
        var seqs = [];
        if (text.indexOf('# STOCKHOLM') === 0) {
            // Prototype-free: a sequence named "constructor" or "toString" is data.
            var order = [], parts = Object.create(null);
            var lines = text.split('\n').slice(1);
            for (var i = 0; i < lines.length; i++) {
                var line = lines[i].trim();
                if (!line || line.charAt(0) === '#') { continue; }
                if (line === '//') { break; }
                var bits = line.split(/\s+/);
                if (bits.length !== 2) { return null; }
                if (!parts[bits[0]]) { order.push(bits[0]); parts[bits[0]] = []; }
                parts[bits[0]].push(bits[1]);
            }
            seqs = order.map(function (n) { return {name: n, sequence: parts[n].join('')}; });
        } else if (text.charAt(0) === '>') {
            var cur = null;
            text.split('\n').forEach(function (l) {
                l = l.trim();
                if (l.charAt(0) === '>') {
                    var nm = l.slice(1).trim().split(/\s+/)[0];
                    cur = {name: nm || 'seq' + (seqs.length + 1), sequence: ''};
                    seqs.push(cur);
                } else if (l && cur) {
                    cur.sequence += l.replace(/\s+/g, '');
                }
            });
        } else {
            return null;
        }
        return seqs.length && seqs.some(function (s) { return s.sequence; }) ? seqs : null;
    }

    function Alignment(root) {
        this.root = root;
        this.cfg = {};
        try { this.cfg = JSON.parse(root.getAttribute('data-sa-config') || '{}'); } catch (e) { this.cfg = {}; }
        this.t = this.cfg.texts || {};
        this.labels = this.cfg.labels || [];
        this.color = Object.create(null);
        this.labels.forEach(function (l) { this.color[l.name] = l.color; }, this);
        this.input = root.querySelector('.annotation-data-input');
        this.stage = root.querySelector('.sa-stage');
        this.palette = root.querySelector('.sa-palette');
        this.status = root.querySelector('.sa-status');
        this.list = root.querySelector('.sa-list');
        this.addBox = root.querySelector('.sa-add');
        this.shown = root.querySelector('.sa-shown');
        this.answer = {regions: [], next_id: 1};
        this.active = this.labels.length ? this.labels[0].name : '';
        this.anchor = null;     // {i, position}: the first corner of a region
        this.msa = null;
        this.seqs = null;
        this.length = 0;
        this.start = 1;         // first column shown
        this.span = 0;          // columns shown
    }

    Alignment.prototype.restore = function () {
        var h = this.input;
        if (!h || !h.value) { return; }
        if (h.getAttribute('data-server-set') !== 'true' && h.getAttribute('data-modified') !== 'true') { return; }
        try {
            var a = JSON.parse(h.value), top = 0, self = this;
            this.storedUnreadable = !!(a && a.unreadable);
            (a && Array.isArray(a.regions) ? a.regions : []).forEach(function (r) {
                if (!r || !Array.isArray(r.rows) || !Array.isArray(r.columns) || !r.id) { return; }
                self.answer.regions.push({id: String(r.id), rows: [Number(r.rows[0]), Number(r.rows[1])],
                                          sequences: Array.isArray(r.sequences) ? r.sequences.map(String) : [],
                                          columns: [Number(r.columns[0]), Number(r.columns[1])],
                                          label: String(r.label || '')});
                var m = /^reg-(\d+)$/.exec(String(r.id));
                if (m) { top = Math.max(top, parseInt(m[1], 10)); }
            });
            var next = parseInt(a && a.next_id, 10);
            this.answer.next_id = Math.max(isFinite(next) ? next : 1, top + 1);
        } catch (e) { console.error('[sequence_alignment] stored answer unreadable', e); }
    };

    Alignment.prototype.write = function (extra) {
        var h = this.input;
        if (!h) { return; }
        h.value = JSON.stringify(Object.assign({regions: this.answer.regions, next_id: this.answer.next_id}, extra || {}));
        h.setAttribute('data-modified', 'true');
        h.dispatchEvent(new Event('change', {bubbles: true}));
        h.dispatchEvent(new Event('input', {bubbles: true}));
    };

    Alignment.prototype.say = function (text) { if (this.status) { this.status.textContent = text; } };

    Alignment.prototype.init = function () {
        var self = this;
        this.restore();
        this.renderPalette();
        this.root.addEventListener('click', function (e) {
            var b = e.target.closest && e.target.closest('[data-sa-action], [data-sa-label]');
            if (!b || !self.root.contains(b)) { return; }
            if (b.hasAttribute('data-sa-label')) { self.setActive(b.getAttribute('data-sa-label')); return; }
            var a = b.getAttribute('data-sa-action');
            if (a === 'prev') { self.setWindow(self.start - self.span); }
            if (a === 'next') { self.setWindow(self.start + self.span); }
        });
        // On the document: a click on the canvas does not move focus into
        // the scheme, so a listener there would not hear Escape.
        document.addEventListener('keydown', function (e) {
            if (e.key === 'Escape' && self.anchor) { self.cancel(); }
        });
        Promise.all([loadMsa(), fetchItem()]).then(function (res) {
            var seqs = parseAlignment((res[1] || {})[self.cfg.alignmentField || 'alignment']);
            if (!seqs) { self.unreadable(); return; }
            self.seqs = seqs;
            self.length = Math.max.apply(null, seqs.map(function (s) { return s.sequence.length; }));
            return self.draw().then(function () {
                // Readable now, though an earlier visit could not read it.
                if (self.storedUnreadable) { self.write(); }
                self.renderAdd();
                self.renderList();
                self.say(self.t.pick_start || '');
            });
        }).catch(function (err) {
            // The viewer or the item failed to load (network, a deploy in
            // between): say so and store nothing. Only an alignment that does
            // not parse is recorded as unreadable.
            console.error('[sequence_alignment]', err);
            self.stage.textContent = '';
            var p = document.createElement('p');
            p.className = 'sa-loading';
            p.setAttribute('role', 'alert');
            p.textContent = self.t.load_failed || 'The alignment viewer could not load. Reload the page to try again.';
            self.stage.appendChild(p);
            self.say(p.textContent);
        });
    };

    Alignment.prototype.unreadable = function () {
        this.stage.textContent = '';
        var p = document.createElement('p');
        p.className = 'sa-loading';
        p.textContent = this.t.unreadable || 'This item has no alignment that can be read.';
        this.stage.appendChild(p);
        this.say(p.textContent);
        this.root.querySelector('.sa-window').hidden = true;
        if (!this.answer.regions.length) { this.write({unreadable: 'no_alignment'}); }
    };

    Alignment.prototype.draw = function () {
        var self = this;
        this.stage.textContent = '';
        var el = document.createElement('nightingale-msa');
        var tile = this.cfg.tileHeight || 20;
        var width = Math.max(240, this.stage.clientWidth - 4);
        el.setAttribute('width', String(width));
        el.setAttribute('height', String(Math.min(this.seqs.length, 25) * tile));
        el.setAttribute('tile-height', String(tile));
        // At most a quarter of the stage, so a phone still shows columns at
        // MIN_TILE pixels; 0 hides the names, as the config says.
        var lw = typeof this.cfg.labelWidth === 'number' ? this.cfg.labelWidth : 140;
        lw = Math.min(lw, Math.floor(width / 4));
        this.labelWidth = lw;
        el.setAttribute('label-width', String(lw));
        el.setAttribute('color-scheme', this.cfg.colorScheme || 'clustal2');
        this.stage.appendChild(el);
        // A window of columns at least MIN_TILE pixels wide each.
        this.span = Math.max(10, Math.floor((width - lw) / MIN_TILE));
        el.addEventListener('onResidueClick', function (e) { self.residueClick(e.detail); });
        el.addEventListener('onResidueMouseEnter', function (e) {
            if (self.anchor && e.detail) { self.paint(self.regionFrom(self.anchor, e.detail)); }
        });
        // The data only takes once the element has rendered: set before its
        // first update, the canvas viewer does not exist yet and the
        // sequences never reach it.
        return Promise.resolve(el.updateComplete).then(function () {
            el.data = self.seqs;
            self.msa = el;
            self.setWindow(1);
            self.paint();
        });
    };

    Alignment.prototype.setWindow = function (start) {
        if (!this.msa) { return; }
        var last = Math.max(1, this.length - this.span + 1);
        this.start = Math.min(Math.max(1, start), last);
        var end = Math.min(this.length, this.start + this.span - 1);
        this.msa.setAttribute('display-start', String(this.start));
        this.msa.setAttribute('display-end', String(end));
        var whole = this.span >= this.length;
        this.root.querySelector('.sa-window').hidden = whole;
        if (this.shown) {
            this.shown.textContent = (this.t.columns_shown || 'Columns') + ' ' + this.start + '–' + end + ' / ' + this.length;
        }
        this.root.querySelector('[data-sa-action="prev"]').disabled = this.start <= 1;
        this.root.querySelector('[data-sa-action="next"]').disabled = end >= this.length;
    };

    Alignment.prototype.setActive = function (name) {
        this.active = name;
        this.renderPalette();
    };

    Alignment.prototype.renderPalette = function () {
        var p = this.palette;
        if (!p) { return; }
        p.textContent = '';
        var self = this;
        this.labels.forEach(function (l) {
            var b = document.createElement('button');
            b.type = 'button';
            b.className = 'sa-btn';
            b.setAttribute('data-sa-label', l.name);
            b.setAttribute('aria-pressed', l.name === self.active ? 'true' : 'false');
            var sw = document.createElement('span');
            sw.className = 'sa-swatch';
            sw.style.background = l.color;
            sw.setAttribute('aria-hidden', 'true');
            b.appendChild(sw);
            b.appendChild(document.createTextNode(l.name));
            p.appendChild(b);
        });
    };

    Alignment.prototype.regionFrom = function (a, b) {
        var i0 = Math.min(a.i, b.i), i1 = Math.max(a.i, b.i);
        var c0 = Math.min(a.position, b.position) + 1, c1 = Math.max(a.position, b.position) + 1;
        return {rows: [i0, i1], columns: [c0, c1]};
    };

    Alignment.prototype.residueClick = function (d) {
        if (!d || typeof d.i !== 'number' || typeof d.position !== 'number') { return; }
        if (!this.anchor) {
            this.anchor = {i: d.i, position: d.position};
            this.paint(this.regionFrom(this.anchor, this.anchor));
            this.say(this.t.pick_end || 'Click the opposite corner of the region. Escape cancels.');
            return;
        }
        var r = this.regionFrom(this.anchor, d);
        this.anchor = null;
        this.addRegion(r.rows[0], r.rows[1], r.columns[0], r.columns[1], this.active);
    };

    Alignment.prototype.cancel = function () {
        this.anchor = null;
        this.paint();
        this.say(this.t.cancelled || '');
    };

    /* A sequence's name, with its row number when another has the same name. */
    Alignment.prototype.nameOf = function (i) {
        var s = this.seqs[i];
        if (!s) { return '?'; }
        if (!this.repeated) {
            var count = Object.create(null);
            this.seqs.forEach(function (q) { count[q.name] = (count[q.name] || 0) + 1; });
            this.repeated = count;
        }
        return this.repeated[s.name] > 1 ? s.name + ' (' + (i + 1) + ')' : s.name;
    };

    Alignment.prototype.describe = function (r) {
        var who = r.rows[0] === r.rows[1] ? this.nameOf(r.rows[0])
            : this.nameOf(r.rows[0]) + '–' + this.nameOf(r.rows[1]);
        return who + ', ' + (this.t.columns_shown || 'Columns').toLowerCase() + ' ' + r.columns[0]
            + (r.columns[1] !== r.columns[0] ? '–' + r.columns[1] : '');
    };

    Alignment.prototype.addRegion = function (i0, i1, c0, c1, label) {
        var r = {id: 'reg-' + this.answer.next_id, rows: [i0, i1],
                 sequences: [this.seqs[i0].name, this.seqs[i1].name], columns: [c0, c1], label: label || ''};
        this.answer.next_id += 1;
        this.answer.regions.push(r);
        this.write();
        this.paint();
        this.renderList();
        this.say((this.t.region_added || 'Region added') + ': ' + (label ? label + ', ' : '') + this.describe(r));
        return r;
    };

    /* The regions as <nightingale-msa> features, and the one being drawn. */
    Alignment.prototype.paint = function (preview) {
        if (!this.msa) { return; }
        var self = this;
        var feats = this.answer.regions.map(function (r) {
            var c = self.color[r.label] || '#71717a';
            return {id: r.id, sequences: {from: r.rows[0], to: r.rows[1]},
                    residues: {from: r.columns[0], to: r.columns[1]},
                    fillColor: c, borderColor: c, mouseOverFillColor: c, mouseOverBorderColor: '#27272a'};
        });
        if (preview) {
            feats.push({id: '', sequences: {from: preview.rows[0], to: preview.rows[1]},
                        residues: {from: preview.columns[0], to: preview.columns[1]},
                        fillColor: '#6d28d9', borderColor: '#6d28d9'});
        }
        this.msa.features = feats;
        this.features = feats;      // the element has no getter for them
    };

    function option(value, text) {
        var o = document.createElement('option');
        o.value = value;
        o.textContent = text;
        return o;
    }

    /* Menus and number boxes that add a region without the mouse. */
    Alignment.prototype.renderAdd = function () {
        var self = this, box = this.addBox;
        if (!box) { return; }
        box.textContent = '';
        var row = document.createElement('div');
        row.className = 'sa-add-row';
        function field(text, control) {
            var lab = document.createElement('label');
            lab.className = 'sa-add-field';
            lab.appendChild(document.createTextNode(text + ' '));
            lab.appendChild(control);
            row.appendChild(lab);
            return control;
        }
        function seqSelect(text, idx) {
            var s = document.createElement('select');
            s.className = 'sa-select';
            self.seqs.forEach(function (q, i) { s.appendChild(option(String(i), self.nameOf(i))); });
            s.value = String(idx);
            return field(text, s);
        }
        function colBox(text, v) {
            var n = document.createElement('input');
            n.type = 'number';
            n.className = 'sa-num';
            n.min = '1';
            n.max = String(self.length);
            n.value = String(v);
            return field(text, n);
        }
        var s0 = seqSelect(this.t.first_seq || 'First sequence', 0);
        var s1 = seqSelect(this.t.last_seq || 'Last sequence', this.seqs.length - 1);
        var c0 = colBox(this.t.first_col || 'First column', 1);
        var c1 = colBox(this.t.last_col || 'Last column', Math.min(10, this.length));
        var lab = document.createElement('select');
        lab.className = 'sa-select';
        this.labels.forEach(function (l) { lab.appendChild(option(l.name, l.name)); });
        field(this.t.label || 'Label', lab);
        var add = document.createElement('button');
        add.type = 'button';
        add.className = 'sa-btn sa-add-btn';
        add.textContent = this.t.add || 'Add region';
        add.addEventListener('click', function () {
            var a = Math.max(1, Math.min(self.length, parseInt(c0.value, 10) || 1));
            var b = Math.max(1, Math.min(self.length, parseInt(c1.value, 10) || 1));
            var i = parseInt(s0.value, 10), j = parseInt(s1.value, 10);
            self.addRegion(Math.min(i, j), Math.max(i, j), Math.min(a, b), Math.max(a, b), lab.value);
        });
        row.appendChild(add);
        var h = document.createElement('p');
        h.className = 'sa-add-title';
        h.textContent = this.t.add_row || 'Add a region';
        box.appendChild(h);
        box.appendChild(row);
    };

    Alignment.prototype.renderList = function () {
        var self = this, list = this.list;
        if (!list) { return; }
        list.textContent = '';
        var regs = this.answer.regions.slice().sort(function (x, y) {
            return x.columns[0] - y.columns[0] || x.rows[0] - y.rows[0];
        });
        if (!regs.length) {
            var p = document.createElement('p');
            p.className = 'sa-empty';
            p.textContent = this.t.none_yet || 'No regions yet.';
            list.appendChild(p);
            return;
        }
        var table = document.createElement('table');
        table.className = 'sa-table';
        regs.forEach(function (r) {
            var text = self.seqs ? self.describe(r) : r.id;
            var tr = document.createElement('tr');
            var th = document.createElement('th');
            th.scope = 'row';
            th.textContent = text;
            var td = document.createElement('td');
            var sel = document.createElement('select');
            sel.className = 'sa-select';
            sel.setAttribute('aria-label', (self.t.label || 'Label') + ': ' + text);
            sel.appendChild(option('', self.t.unlabeled || 'No label'));
            self.labels.forEach(function (l) { sel.appendChild(option(l.name, l.name)); });
            sel.value = r.label || '';
            sel.addEventListener('change', function () { r.label = sel.value; self.write(); self.paint(); });
            sel.addEventListener('focus', function () {
                // Bring the region into view.
                if (r.columns[0] < self.start || r.columns[0] >= self.start + self.span) { self.setWindow(r.columns[0]); }
            });
            var del = document.createElement('button');
            del.type = 'button';
            del.className = 'sa-btn';
            del.textContent = self.t.delete || 'Delete';
            del.setAttribute('aria-label', (self.t.delete || 'Delete') + ': ' + text);
            del.addEventListener('click', function () {
                self.answer.regions = self.answer.regions.filter(function (x) { return x.id !== r.id; });
                self.write();
                self.paint();
                self.renderList();
            });
            td.appendChild(sel);
            td.appendChild(del);
            tr.appendChild(th);
            tr.appendChild(td);
            table.appendChild(tr);
        });
        list.appendChild(table);
    };

    function boot() {
        document.querySelectorAll('.sequence-alignment-container').forEach(function (root) {
            if (root._saAlignment) { return; }
            try {
                root._saAlignment = new Alignment(root);
                root._saAlignment.init();
            } catch (e) {
                console.error('[sequence_alignment] failed to start', e);
            }
        });
    }

    window.PotatoSequenceAlignment = {Alignment: Alignment, parseAlignment: parseAlignment, boot: boot};
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = {parseAlignment: parseAlignment};
    }
    if (typeof document !== 'undefined') {
        if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', boot); }
        else { boot(); }
    }
})();
