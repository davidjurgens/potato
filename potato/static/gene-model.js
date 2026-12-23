/*
 * Gene model curation (annotation_type: gene_model).
 *
 * One editor per .gene-model-container. The candidates and the reference
 * bases come from /api/gene_model/models; checks from /api/gene_model/check.
 * The answer is one JSON value in the container's .annotation-data-input:
 *
 *   {decision: "accepted" | "edited" | "no_gene", based_on: id | null,
 *    transcripts: [{id, seqid, strand, exons: [[a, b], ...], cds: [lo, hi] | null}]}
 *
 * plus an `edits` log: one entry per change, with who made it and when.
 *
 * Coordinates are 1-based and inclusive, as in GFF.
 *
 * Gestures on "Your model": click an exon to select it; drag its edges
 * (snapping to candidate junctions and splice-site dinucleotides, Alt to
 * turn snapping off); drag on an empty part of the row to draw an exon.
 * Drag the ruler to pan. Keys, with the stage focused: Tab / Shift+Tab next
 * or previous exon, [ and ] pick its start or end, Left / Right move that
 * edge one base (Shift: 10), Alt+Left / Alt+Right jump it to the next splice
 * site, Delete removes the exon, + and - zoom, Ctrl+Z / Ctrl+Shift+Z undo
 * and redo, Escape clears the selection.
 */
(function () {
    'use strict';

    var SVGNS = 'http://www.w3.org/2000/svg';
    var ROW = 34, RULER = 36, SEQ_ROW = 16, LABEL_ROW = 16, PAD = 6, ARC_ROW = 30;
    var MAX_EDITS = 1000;
    var MERGE_MS = 5000;      // nudges of one edge this close together are one edit
    var EDGE_PX = 6;          // how far outside an exon its edge can be grabbed
    var SNAP_PX = 8;

    function svg(tag, attrs, parent) {
        var el = document.createElementNS(SVGNS, tag);
        Object.keys(attrs || {}).forEach(function (k) { el.setAttribute(k, attrs[k]); });
        if (parent) { parent.appendChild(el); }
        return el;
    }

    function fill(template, values) {
        return String(template || '').replace(/\{(\w+)\}/g, function (m, k) {
            return values && values[k] !== undefined ? String(values[k]) : m;
        });
    }

    function clone(x) { return JSON.parse(JSON.stringify(x)); }

    function whole(v) { return typeof v === 'number' && isFinite(v) && Math.floor(v) === v; }

    /* Stored transcripts the editor can draw: objects with at least one
       [start, end] exon. Anything else in a stored answer is dropped rather
       than allowed to stop the editor. */
    function usable(list) {
        return (Array.isArray(list) ? list : []).filter(function (t) {
            return t && typeof t === 'object' && Array.isArray(t.exons) && t.exons.length &&
                t.exons.every(function (e) {
                    return Array.isArray(e) && e.length === 2 && whole(e[0]) && whole(e[1]) &&
                        e[0] >= 1 && e[1] >= e[0];
                });
        }).map(function (t) {
            return {id: String(t.id || ''), seqid: String(t.seqid || ''),
                    strand: t.strand === '-' ? '-' : '+', exons: t.exons,
                    cds: Array.isArray(t.cds) && t.cds.length === 2 ? t.cds : null};
        });
    }

    function GeneModelEditor(root) {
        this.root = root;
        try { this.cfg = JSON.parse(root.getAttribute('data-gm-config') || '{}'); }
        catch (e) { this.cfg = {}; }
        this.t = this.cfg.texts || {};
        this.input = root.querySelector('.annotation-data-input');
        this.stage = root.querySelector('.gm-stage');
        this.statusEl = root.querySelector('.gm-status');
        this.checksEl = root.querySelector('.gm-checks-body');
        this.tabsEl = root.querySelector('.gm-isoforms');
        this.answer = {decision: null, based_on: null, transcripts: [], edits: []};
        this.active = 0;
        this.sel = -1;
        this.edge = 'end';
        this.history = [];
        this.future = [];
        this.candidates = [];
        this.junctions = [];
        this.checks = {};
        this.locus = null;
        this.view = null;
        this.seq = null;
        this._checkToken = 0;
    }

    GeneModelEditor.prototype.text = function (key, values) {
        return fill(this.t[key] || key, values);
    };

    GeneModelEditor.prototype.status = function (message) {
        this.statusEl.textContent = message || '';
    };

    GeneModelEditor.prototype.init = function () {
        var self = this;
        this.restore();
        this.root.querySelectorAll('[data-gm-action]').forEach(function (btn) {
            btn.addEventListener('click', function () { self.action(btn.getAttribute('data-gm-action')); });
        });
        this.stage.addEventListener('keydown', function (e) { self.onKey(e); });
        if (window.ResizeObserver) {
            new ResizeObserver(function () { self.render(); }).observe(this.stage);
        }
        var instance = document.getElementById('instance_id');
        var params = new URLSearchParams({schema: this.cfg.schema || '',
                                          instance_id: instance ? instance.value : ''});
        fetch('/api/gene_model/models?' + params.toString(), {credentials: 'same-origin'})
            .then(function (r) {
                return r.json().catch(function () { return {}; }).then(function (body) {
                    if (!r.ok) { throw new Error(body.error || ('HTTP ' + r.status)); }
                    return body;
                });
            })
            .then(function (body) { self.loaded(body); })
            .catch(function (err) {
                self.stage.replaceChildren();
                var p = document.createElement('p');
                p.className = 'gm-error';
                p.setAttribute('role', 'alert');
                p.textContent = err.message;
                self.stage.appendChild(p);
            });
    };

    /* The stored answer counts only when the server set it or this page
       wrote it: browsers restore hidden inputs across reloads. */
    GeneModelEditor.prototype.restore = function () {
        var h = this.input;
        if (!h || !h.value) { return; }
        if (h.getAttribute('data-server-set') !== 'true' && h.getAttribute('data-modified') !== 'true') { return; }
        try {
            var a = JSON.parse(h.value);
            if (a && typeof a === 'object') {
                this.answer = {decision: a.decision || null, based_on: a.based_on || null,
                               transcripts: usable(a.transcripts),
                               edits: (Array.isArray(a.edits) ? a.edits : []).filter(function (x) {
                                   return x && typeof x === 'object' && !Array.isArray(x);
                               })};
            }
        } catch (e) { console.error('[gene_model] stored answer unreadable', e); }
    };

    GeneModelEditor.prototype.loaded = function (body) {
        this.candidates = body.candidates || [];
        this.junctions = body.junctions || [];
        this.seq = body.sequence || null;
        this.hasReference = !!body.reference;
        var locus = body.locus;
        if (!locus && this.answer.transcripts.length) {
            var ex = this.allExons(this.answer.transcripts);
            locus = {seqid: this.answer.transcripts[0].seqid, start: ex.lo, end: ex.hi};
        }
        this.locus = locus;
        if (locus) {
            // The locus, widened to take in a stored model that reaches past
            // it (on the same sequence; one elsewhere is flagged by the checks).
            var lo = locus.start, hi = locus.end;
            var mine = this.answer.transcripts.filter(function (t) { return t.seqid === locus.seqid; });
            if (mine.length) {
                var ex2 = this.allExons(mine);
                lo = Math.min(lo, ex2.lo);
                hi = Math.max(hi, ex2.hi);
            }
            var pad = Math.max(20, Math.round((hi - lo + 1) * 0.05));
            this.view = {start: Math.max(1, lo - pad), end: hi + pad};
        }
        (body.warnings || []).forEach(function (w) { console.warn('[gene_model]', w); });
        this.renderCandidates();
        this.render();
        if (!this.candidates.length) { this.status(this.text('no_candidates')); }
        if (this.answer.transcripts.length) { this.scheduleCheck(); }
        else { this.renderChecks(null); }
    };

    GeneModelEditor.prototype.allExons = function (txs) {
        var lo = Infinity, hi = -Infinity;
        txs.forEach(function (t) {
            (t.exons || []).forEach(function (e) { lo = Math.min(lo, e[0]); hi = Math.max(hi, e[1]); });
        });
        return {lo: lo, hi: hi};
    };

    // ------------------------------------------------------------ answer

    GeneModelEditor.prototype.tx = function () {
        return this.answer.transcripts[this.active] || null;
    };

    GeneModelEditor.prototype.pushHistory = function (state) {
        this.history.push(state);
        if (this.history.length > 200) { this.history.shift(); }
        this.future = [];
    };

    GeneModelEditor.prototype.snapshot = function () {
        this.pushHistory(JSON.stringify({answer: this.answer, active: this.active}));
    };

    /* Append to the answer's history: who, when, what. Successive moves of
       one edge (arrow-key nudges) within MERGE_MS are folded into one. */
    GeneModelEditor.prototype.log = function (entry) {
        var edits = this.answer.edits || (this.answer.edits = []);
        var t = this.tx();
        entry.by = (window.config && window.config.username) || null;
        entry.at = new Date().toISOString();
        if (t && entry.transcript === undefined) { entry.transcript = t.id; }
        var last = edits[edits.length - 1];
        if (last && entry.op === 'move_edge' && last.op === 'move_edge' && last.by === entry.by &&
                last.transcript === entry.transcript && last.exon === entry.exon &&
                last.edge === entry.edge && Date.parse(entry.at) - Date.parse(last.at) < MERGE_MS) {
            last.to = entry.to;
            last.at = entry.at;
        } else {
            edits.push(entry);
        }
        if (edits.length > MAX_EDITS) { edits.splice(0, edits.length - MAX_EDITS); }
    };

    GeneModelEditor.prototype.edited = function (entry) {
        if (this.answer.decision !== 'edited') { this.answer.decision = 'edited'; }
        if (entry) { this.log(entry); }
        this.commit();
    };

    GeneModelEditor.prototype.commit = function () {
        var h = this.input;
        this.answer.transcripts.forEach(function (t) {
            t.exons.sort(function (a, b) { return a[0] - b[0]; });
            // A coding region stays inside its transcript as exons move.
            if (t.cds && t.exons.length) {
                var lo = Math.max(t.cds[0], t.exons[0][0]);
                var hi = Math.min(t.cds[1], t.exons[t.exons.length - 1][1]);
                t.cds = lo <= hi ? [lo, hi] : null;
            }
        });
        // An isoform added before any exon is drawn into it is kept on the
        // page, but it is not part of the answer: a transcript has exons.
        var written = this.answer.transcripts.filter(function (t) { return t.exons.length; });
        var hasAnswer = this.answer.decision === 'no_gene' || written.length;
        if (!hasAnswer) { this.answer.decision = null; this.answer.edits = []; }
        // Emptied: an explicit empty answer, not "". An empty hidden input is
        // never sent, so the server kept the model the curator had removed.
        h.value = JSON.stringify(hasAnswer ? Object.assign({}, this.answer, {transcripts: written})
                                           : {decision: null, transcripts: [], edits: []});
        h.setAttribute('data-modified', 'true');
        h.dispatchEvent(new Event('change', {bubbles: true}));
        h.dispatchEvent(new Event('input', {bubbles: true}));
        this.render();
        this.scheduleCheck();
    };

    GeneModelEditor.prototype.restoreState = function (state) {
        var s = JSON.parse(state);
        this.answer = s.answer;
        this.active = Math.min(s.active, Math.max(0, this.answer.transcripts.length - 1));
        this.sel = -1;
        this.commit();
    };

    GeneModelEditor.prototype.undo = function () {
        if (!this.history.length) { return; }
        this.future.push(JSON.stringify({answer: this.answer, active: this.active}));
        this.restoreState(this.history.pop());
    };

    GeneModelEditor.prototype.redo = function () {
        if (!this.future.length) { return; }
        this.history.push(JSON.stringify({answer: this.answer, active: this.active}));
        this.restoreState(this.future.pop());
    };

    GeneModelEditor.prototype.newId = function () {
        var base = (this.answer.based_on || 'model').split(':').pop();
        var ids = {};
        this.answer.transcripts.forEach(function (t) { ids[t.id] = true; });
        for (var n = 1; ; n++) {
            if (!ids[base + '.t' + n]) { return base + '.t' + n; }
        }
    };

    GeneModelEditor.prototype.useCandidate = function (cand) {
        this.snapshot();
        var edits = this.answer.edits || [];
        this.answer = {decision: 'accepted', based_on: cand.id,
                       transcripts: clone(cand.transcripts).map(function (t) {
                           return {id: t.id, seqid: t.seqid, strand: t.strand,
                                   exons: t.exons, cds: t.cds || null};
                       }),
                       edits: edits};
        this.active = 0;
        this.sel = -1;
        this.log({op: 'use', candidate: cand.id, transcript: null});
        this.commit();
        this.status(this.text('use') + ': ' + cand.id);
    };

    // ------------------------------------------------------------ actions

    GeneModelEditor.prototype.action = function (name) {
        var t = this.tx();
        var ex = t ? t.exons : null;
        switch (name) {
        case 'undo': this.undo(); return;
        case 'redo': this.redo(); return;
        case 'zoom_in': this.zoom(0.5); return;
        case 'zoom_out': this.zoom(2); return;
        case 'no_gene':
            this.snapshot();
            this.answer = {decision: 'no_gene', based_on: null, transcripts: [],
                           edits: this.answer.edits || []};
            this.active = 0;
            this.sel = -1;
            this.log({op: 'no_gene', transcript: null});
            this.commit();
            this.status(this.text('no_gene_set'));
            return;
        case 'add_exon': this.addExon(); return;
        case 'add_isoform':
            this.snapshot();
            var copy = t ? clone(t) : {seqid: this.locus ? this.locus.seqid : '', strand: '+',
                                       exons: [], cds: null};
            var from = t ? t.id : null;
            copy.id = this.newId();
            this.answer.transcripts.push(copy);
            this.active = this.answer.transcripts.length - 1;
            this.sel = -1;
            if (copy.exons.length) { this.edited({op: 'add_isoform', copy_of: from}); } else { this.render(); }
            return;
        }
        if (!t) { return; }
        switch (name) {
        case 'delete_isoform':
            this.snapshot();
            this.log({op: 'delete_isoform'});
            this.answer.transcripts.splice(this.active, 1);
            this.active = Math.max(0, this.active - 1);
            this.sel = -1;
            this.edited();
            return;
        case 'flip_strand':
            this.snapshot();
            t.strand = t.strand === '-' ? '+' : '-';
            this.edited({op: 'flip_strand', strand: t.strand});
            return;
        case 'clear_cds':
            this.snapshot();
            var was = t.cds;
            t.cds = null;
            this.edited({op: 'clear_cds', from: was});
            return;
        case 'find_cds':
            var c = this.checks[t.id];
            if (!c || !c.longest_orf) { this.status(this.text('orf_none')); return; }
            this.snapshot();
            var before = t.cds;
            t.cds = c.longest_orf.slice();
            this.edited({op: 'set_cds', from: before, to: t.cds.slice(), how: 'longest_orf'});
            return;
        }
        if (this.sel < 0 || this.sel >= ex.length) { return; }
        var e = ex[this.sel];
        switch (name) {
        case 'delete_exon':
            this.snapshot();
            this.log({op: 'delete_exon', exon: this.sel + 1, was: e.slice()});
            ex.splice(this.sel, 1);
            this.sel = Math.min(this.sel, ex.length - 1);
            if (!ex.length) {
                this.answer.transcripts.splice(this.active, 1);
                this.active = Math.max(0, this.active - 1);
            }
            this.edited();
            return;
        case 'split_exon':
            var len = e[1] - e[0] + 1;
            if (len < 3) { return; }
            this.snapshot();
            var gap = Math.max(1, Math.floor(len / 3));
            var left = e[0] + Math.floor((len - gap) / 2) - 1;
            ex.splice(this.sel, 1, [e[0], left], [left + gap + 1, e[1]]);
            this.edited({op: 'split_exon', exon: this.sel + 1, was: e.slice()});
            return;
        case 'join_exon':
            if (this.sel + 1 >= ex.length) { return; }
            this.snapshot();
            ex.splice(this.sel, 2, [e[0], ex[this.sel + 1][1]]);
            this.edited({op: 'join_exon', exon: this.sel + 1, to: ex[this.sel].slice()});
            return;
        }
    };

    GeneModelEditor.prototype.addExon = function () {
        if (!this.view) { return; }
        var t = this.tx();
        var span = this.view.end - this.view.start + 1;
        var len = Math.max(10, Math.round(span / 12));
        var start;
        if (t && t.exons.length) {
            var after = t.exons[this.sel >= 0 ? this.sel : t.exons.length - 1];
            var next = t.exons[(this.sel >= 0 ? this.sel : t.exons.length - 1) + 1];
            start = after[1] + Math.max(2, Math.round(len / 2));
            if (next && start + len - 1 >= next[0] - 1) {
                len = next[0] - 2 - start + 1;
                if (len < 1) { return; }
            }
        } else {
            start = Math.round(this.view.start + span / 2 - len / 2);
        }
        this.insertExon([start, start + len - 1]);
    };

    GeneModelEditor.prototype.insertExon = function (e) {
        var t = this.tx();
        var clash = t && t.exons.some(function (x) { return x[0] <= e[1] + 1 && e[0] <= x[1] + 1; });
        if (clash) {
            // Refused before anything is recorded: the redo stack survives.
            this.status(this.text('overlap_new'));
            return false;
        }
        this.snapshot();
        if (!t) {
            t = {id: this.newId(), seqid: this.locus ? this.locus.seqid : '',
                 strand: this.defaultStrand(), exons: [], cds: null};
            this.answer.transcripts.push(t);
            this.active = this.answer.transcripts.length - 1;
        }
        t.exons.push(e);
        t.exons.sort(function (a, b) { return a[0] - b[0]; });
        this.sel = t.exons.indexOf(e);
        if (this.answer.decision === 'no_gene') { this.answer.based_on = null; }
        this.edited({op: 'add_exon', exon: this.sel + 1, to: e.slice()});
        return true;
    };

    GeneModelEditor.prototype.defaultStrand = function () {
        return this.candidates.length ? (this.candidates[0].strand || '+') : '+';
    };

    // --------------------------------------------------------------- view

    GeneModelEditor.prototype.zoom = function (factor, around) {
        if (!this.view) { return; }
        var span = this.view.end - this.view.start + 1;
        var mid = around || (this.view.start + span / 2);
        var next = Math.max(20, Math.round(span * factor));
        var start = Math.max(1, Math.round(mid - (mid - this.view.start) * next / span));
        this.view = {start: start, end: start + next - 1};
        this.render();
        this.syncViewer();
    };

    GeneModelEditor.prototype.pan = function (bases) {
        if (!this.view) { return; }
        var span = this.view.end - this.view.start;
        var start = Math.max(1, this.view.start + Math.round(bases));
        this.view = {start: start, end: start + span};
        this.render();
        this.syncViewer();
    };

    GeneModelEditor.prototype.syncViewer = function () {
        var self = this;
        if (!this.cfg.syncViewer || !window.PotatoViewerFramework || !this.locus) { return; }
        clearTimeout(this._syncTimer);
        this._syncTimer = setTimeout(function () {
            var viewer = window.PotatoViewerFramework.get(self.cfg.syncViewer);
            if (!viewer) { return; }
            var sel = viewer.getSelection();
            sel.locus = self.locus.seqid + ':' + self.view.start + '-' + self.view.end;
            viewer.setSelection(sel);
        }, 200);
    };

    GeneModelEditor.prototype.width = function () {
        return Math.max(200, this.stage.clientWidth - 2);
    };

    GeneModelEditor.prototype.x = function (pos) {
        var span = this.view.end - this.view.start + 1;
        return (pos - this.view.start) / span * this.width();
    };

    GeneModelEditor.prototype.pos = function (x) {
        var span = this.view.end - this.view.start + 1;
        return Math.floor(this.view.start + x / this.width() * span);
    };

    GeneModelEditor.prototype.boundary = function (x) {
        var span = this.view.end - this.view.start + 1;
        return Math.round(this.view.start + x / this.width() * span);
    };

    GeneModelEditor.prototype.base = function (p) {
        if (!this.seq) { return ''; }
        var i = p - this.seq.start;
        return i >= 0 && i < this.seq.bases.length ? this.seq.bases.charAt(i) : '';
    };

    /* Where an exon edge may land: candidate exon ends of the same kind and
       strand, and splice-site dinucleotides when the edge faces an intron. */
    GeneModelEditor.prototype.snapTargets = function (t, index, which) {
        var out = [];
        var internal = which === 'start' ? index > 0 : index < t.exons.length - 1;
        this.candidates.forEach(function (c) {
            c.transcripts.forEach(function (ct) {
                if (ct.strand !== t.strand) { return; }
                ct.exons.forEach(function (e) { out.push(which === 'start' ? e[0] : e[1]); });
            });
        });
        return {junctions: out, splice: internal};
    };

    GeneModelEditor.prototype.isSpliceEdge = function (strand, which, p) {
        if (!this.seq) { return false; }
        if (which === 'start') {
            var two = this.base(p - 2) + this.base(p - 1);
            return two === (strand === '-' ? 'AC' : 'AG');
        }
        var after = this.base(p + 1) + this.base(p + 2);
        return after === (strand === '-' ? 'CT' : 'GT');
    };

    GeneModelEditor.prototype.snap = function (t, index, which, p) {
        if (this.cfg.snap === false) { return p; }
        var basesPerPx = (this.view.end - this.view.start + 1) / this.width();
        var radius = Math.max(1, Math.round(SNAP_PX * basesPerPx));
        var targets = this.snapTargets(t, index, which);
        var best = null;
        // RNA-seq junctions first, on an edge that faces an intron: an exon
        // starts just after an intron and ends just before one.
        (targets.splice ? this.junctions : []).forEach(function (j) {
            if (j.strand !== '.' && j.strand !== t.strand) { return; }
            var q = which === 'start' ? j.end + 1 : j.start - 1;
            if (Math.abs(q - p) <= radius && (best === null || Math.abs(q - p) < Math.abs(best - p))) {
                best = q;
            }
        });
        if (best !== null) { return best; }
        targets.junctions.forEach(function (q) {
            if (Math.abs(q - p) <= radius && (best === null || Math.abs(q - p) < Math.abs(best - p))) {
                best = q;
            }
        });
        if (best !== null) { return best; }
        if (targets.splice && this.seq) {
            for (var d = 0; d <= radius; d++) {
                if (this.isSpliceEdge(t.strand, which, p - d)) { return p - d; }
                if (this.isSpliceEdge(t.strand, which, p + d)) { return p + d; }
            }
        }
        return p;
    };

    /* Move one edge of exon *index* to *p*, kept inside its neighbours. */
    GeneModelEditor.prototype.setEdge = function (t, index, which, p) {
        var e = t.exons[index];
        var prev = t.exons[index - 1], next = t.exons[index + 1];
        if (which === 'start') {
            p = Math.max(p, prev ? prev[1] + 2 : 1);
            p = Math.min(p, e[1]);
            e[0] = p;
        } else {
            p = Math.min(p, next ? next[0] - 2 : Infinity);
            p = Math.max(p, e[0]);
            e[1] = p;
        }
    };

    /* The next splice-site position for exon *index*'s edge, searching from
       *from* in *dir* no further than the edge may go (its neighbours keep a
       base of intron; the other edge of its own exon). */
    GeneModelEditor.prototype.nextSplice = function (t, index, which, from, dir) {
        if (!this.seq) { return null; }
        var e = t.exons[index], prev = t.exons[index - 1], next = t.exons[index + 1];
        var lo = this.seq.start, hi = this.seq.start + this.seq.bases.length - 1;
        if (which === 'start') {
            lo = Math.max(lo, prev ? prev[1] + 2 : 1);
            hi = Math.min(hi, e[1]);
        } else {
            lo = Math.max(lo, e[0]);
            hi = Math.min(hi, next ? next[0] - 2 : hi);
        }
        for (var p = from + dir; p >= lo && p <= hi; p += dir) {
            if (this.isSpliceEdge(t.strand, which, p)) { return p; }
        }
        return null;
    };

    // ---------------------------------------------------------- keyboard

    GeneModelEditor.prototype.onKey = function (e) {
        var t = this.tx();
        var key = e.key;
        var mod = e.ctrlKey || e.metaKey;
        var handled = true;
        if (mod && (key === 'z' || key === 'Z')) {
            if (e.shiftKey) { this.redo(); } else { this.undo(); }
        } else if (mod && (key === 'y' || key === 'Y')) {
            this.redo();
        } else if (mod) {
            handled = false;
        } else if (key === '+' || key === '=') {
            this.zoom(0.5);
        } else if (key === '-' || key === '_') {
            this.zoom(2);
        } else if (key === 'Escape') {
            if (this.sel < 0) { handled = false; }
            this.sel = -1;
            this.render();
        } else if (key === 'Tab' && t && t.exons.length) {
            // Nothing selected: Tab enters at the first exon, Shift+Tab leaves.
            var next = this.sel < 0 ? (e.shiftKey ? -1 : 0) : this.sel + (e.shiftKey ? -1 : 1);
            if (next < 0 || next >= t.exons.length) {
                handled = false;          // let focus leave the editor
                this.sel = -1;
                this.render();
            } else {
                this.sel = next;
                this.render();
                this.announceExon();
            }
        } else if (key === '[' || key === ']') {
            this.edge = key === '[' ? 'start' : 'end';
            this.render();
            this.announceExon();
        } else if ((key === 'ArrowLeft' || key === 'ArrowRight') && t && this.sel >= 0) {
            var dir = key === 'ArrowLeft' ? -1 : 1;
            var e0 = t.exons[this.sel];
            var cur = this.edge === 'start' ? e0[0] : e0[1];
            var target = cur + dir * (e.shiftKey ? 10 : 1);
            if (e.altKey) {
                var internal = this.edge === 'start' ? this.sel > 0 : this.sel < t.exons.length - 1;
                if (!internal) { this.status(this.text('terminal_edge')); return this.consume(e); }
                if (!this.seq) { this.status(this.text('no_reference')); return this.consume(e); }
                target = this.nextSplice(t, this.sel, this.edge, cur, dir);
                if (target === null) { return this.consume(e); }
            }
            var before = JSON.stringify({answer: this.answer, active: this.active});
            this.setEdge(t, this.sel, this.edge, target);
            var now = this.edge === 'start' ? e0[0] : e0[1];
            if (now === cur) { return this.consume(e); }      // against a limit: no edit
            this.pushHistory(before);
            this.edited({op: 'move_edge', exon: this.sel + 1, edge: this.edge, from: cur, to: now});
            this.announceExon();
        } else if (key === 'ArrowLeft' || key === 'ArrowRight') {
            if (!this.view) { handled = false; }
            else { this.pan((key === 'ArrowLeft' ? -1 : 1) * (this.view.end - this.view.start + 1) / 10); }
        } else if ((key === 'Delete' || key === 'Backspace') && this.sel >= 0) {
            this.action('delete_exon');
        } else {
            handled = false;
        }
        if (handled) { this.consume(e); }
    };

    GeneModelEditor.prototype.consume = function (e) {
        e.preventDefault();
        e.stopPropagation();
    };

    GeneModelEditor.prototype.announceExon = function () {
        var t = this.tx();
        if (!t || this.sel < 0) { return; }
        var e = t.exons[this.sel];
        this.status(this.text('exon_status', {n: this.sel + 1, start: e[0], end: e[1],
                                               length: e[1] - e[0] + 1}) + '; ' +
                    this.text(this.edge === 'start' ? 'edge_start' : 'edge_end'));
    };

    // ------------------------------------------------------------ drawing

    GeneModelEditor.prototype.renderCandidates = function () {
        var self = this;
        var box = this.root.querySelector('.gm-candidates');
        if (!box) {
            box = document.createElement('div');
            box.className = 'gm-candidates';
            this.tabsEl.parentNode.insertBefore(box, this.tabsEl);
        }
        box.replaceChildren();
        if (!this.candidates.length) { return; }
        var h = document.createElement('span');
        h.className = 'gm-candidates-title';
        h.textContent = this.text('candidates') + ':';
        box.appendChild(h);
        this.candidates.forEach(function (c) {
            var b = document.createElement('button');
            b.type = 'button';
            b.className = 'gm-btn gm-use';
            b.setAttribute('data-candidate', c.id);
            b.textContent = self.text('use') + ': ' + c.id + ' (' + c.transcripts.length + ')';
            b.addEventListener('click', function () { self.useCandidate(c); });
            box.appendChild(b);
        });
    };

    GeneModelEditor.prototype.renderTabs = function () {
        var self = this;
        this.tabsEl.replaceChildren();
        this.answer.transcripts.forEach(function (t, i) {
            var b = document.createElement('button');
            b.type = 'button';
            b.className = 'gm-tab';
            b.setAttribute('aria-pressed', i === self.active ? 'true' : 'false');
            b.textContent = self.text('isoform', {n: i + 1}) + ' (' + t.id + ', ' + t.strand + ')';
            b.addEventListener('click', function () {
                self.active = i;
                self.sel = -1;
                self.render();
            });
            self.tabsEl.appendChild(b);
        });
        var noGene = this.answer.decision === 'no_gene';
        this.root.classList.toggle('gm-no-gene', noGene);
        var ng = this.root.querySelector('[data-gm-action="no_gene"]');
        if (ng) { ng.setAttribute('aria-pressed', noGene ? 'true' : 'false'); }
    };

    GeneModelEditor.prototype.drawTranscript = function (g, t, y, opts) {
        var self = this;
        var mid = y + ROW / 2;
        var exons = (t.exons || []).slice().sort(function (a, b) { return a[0] - b[0]; });
        if (!exons.length) { return; }
        var x0 = this.x(exons[0][0]), x1 = this.x(exons[exons.length - 1][1] + 1);
        svg('line', {x1: x0, x2: x1, y1: mid, y2: mid, 'class': 'gm-intron'}, g);
        // Strand arrows along the introns.
        for (var cx = Math.max(x0, 0) + 12; cx < Math.min(x1, this.width()) - 6; cx += 40) {
            var d = t.strand === '-' ? 'M' + (cx + 3) + ',' + (mid - 3) + ' L' + cx + ',' + mid + ' L' + (cx + 3) + ',' + (mid + 3)
                : 'M' + (cx - 3) + ',' + (mid - 3) + ' L' + cx + ',' + mid + ' L' + (cx - 3) + ',' + (mid + 3);
            svg('path', {d: d, 'class': 'gm-strand'}, g);
        }
        var cds = t.cds;
        exons.forEach(function (e, i) {
            var ex = self.x(e[0]), w = Math.max(1, self.x(e[1] + 1) - ex);
            var r = svg('rect', {x: ex, y: mid - 5, width: w, height: 10, 'class': 'gm-exon gm-utr'}, g);
            if (cds && cds[0] <= e[1] && cds[1] >= e[0]) {
                var a = Math.max(e[0], cds[0]), b = Math.min(e[1], cds[1]);
                svg('rect', {x: self.x(a), y: mid - 9, width: Math.max(1, self.x(b + 1) - self.x(a)),
                             height: 18, 'class': 'gm-exon gm-cds'}, g);
            }
            if (opts.editable) {
                var hit = svg('rect', {x: ex - EDGE_PX, y: mid - 11, width: w + 2 * EDGE_PX, height: 22,
                                       'class': 'gm-hit', 'data-exon': i}, g);
                if (opts.active && i === self.sel) {
                    r.setAttribute('class', r.getAttribute('class') + ' gm-selected');
                    svg('rect', {x: ex - 1, y: mid - 12, width: w + 2, height: 24, 'class': 'gm-selection'}, g);
                    var edgeX = self.edge === 'start' ? ex : ex + w;
                    svg('line', {x1: edgeX, x2: edgeX, y1: mid - 14, y2: mid + 14, 'class': 'gm-edge-mark'}, g);
                }
                hit.addEventListener('pointerdown', function (ev) { self.onExonDown(ev, opts.index, i); });
            }
        });
    };

    GeneModelEditor.prototype.render = function () {
        var self = this;
        this.renderTabs();
        if (!this.view) { return; }
        var W = this.width();
        var span = this.view.end - this.view.start + 1;
        var showSeq = this.seq && span <= W / 7;
        var candRows = 0;
        this.candidates.forEach(function (c) { candRows += c.transcripts.length; });
        var mine = Math.max(1, this.answer.transcripts.length);
        var arcs = this.junctions.length ? LABEL_ROW + ARC_ROW : 0;
        var top = RULER + (showSeq ? SEQ_ROW : 0);
        var height = top + arcs + (this.candidates.length * LABEL_ROW) + candRows * ROW + LABEL_ROW + mine * ROW + PAD;
        var root = svg('svg', {width: W, height: height, 'class': 'gm-svg', role: 'img',
                               'aria-label': this.text('your_model')});
        // Ruler, dragged to pan.
        var ruler = svg('g', {'class': 'gm-ruler'}, root);
        svg('rect', {x: 0, y: 0, width: W, height: RULER, 'class': 'gm-ruler-bg'}, ruler);
        var step = Math.pow(10, Math.floor(Math.log10(Math.max(1, span / 6))));
        if (span / step > 12) { step *= 5; } else if (span / step > 6) { step *= 2; }
        for (var p = Math.ceil(this.view.start / step) * step; p <= this.view.end; p += step) {
            var tx = this.x(p);
            svg('line', {x1: tx, x2: tx, y1: RULER - 6, y2: RULER, 'class': 'gm-tick'}, ruler);
            var label = svg('text', {x: tx + 2, y: RULER - 7, 'class': 'gm-tick-label'}, ruler);
            label.textContent = p.toLocaleString();
        }
        var lt = svg('text', {x: 4, y: 11, 'class': 'gm-locus'}, ruler);
        lt.textContent = (this.locus ? this.locus.seqid + ':' : '') + this.view.start.toLocaleString() +
            '-' + this.view.end.toLocaleString();
        ruler.addEventListener('pointerdown', function (ev) { self.onRulerDown(ev); });
        if (showSeq) {
            var sg = svg('g', {'class': 'gm-seq'}, root);
            var bw = W / span;
            for (var q = this.view.start; q <= this.view.end; q++) {
                var ch = this.base(q);
                if (!ch) { continue; }
                var st = svg('text', {x: this.x(q) + bw / 2, y: RULER + SEQ_ROW - 4,
                                      'class': 'gm-base gm-base-' + ch}, sg);
                st.textContent = ch;
            }
        }
        var y = top;
        if (this.junctions.length) {
            var names = {};
            this.junctions.forEach(function (j) { names[j.source] = true; });
            var jl = svg('text', {x: 4, y: y + LABEL_ROW - 4, 'class': 'gm-row-label'}, root);
            jl.textContent = Object.keys(names).join(', ');
            y += LABEL_ROW;
            var maxScore = Math.max.apply(null, this.junctions.map(function (j) { return j.score || 0; }).concat([1]));
            var jg = svg('g', {'class': 'gm-junctions'}, root);
            this.junctions.forEach(function (j) {
                var xa = self.x(j.start), xb = self.x(j.end + 1);
                if (xb < 0 || xa > W) { return; }
                var w = 1 + 3 * Math.log(1 + (j.score || 0)) / Math.log(1 + maxScore);
                svg('path', {d: 'M' + xa + ',' + (y + ARC_ROW - 2) + ' Q' + ((xa + xb) / 2) + ',' + (y - ARC_ROW * 0.6) +
                    ' ' + xb + ',' + (y + ARC_ROW - 2), 'class': 'gm-junction', 'stroke-width': w.toFixed(2)}, jg);
            });
            y += ARC_ROW;
        }
        this.candidates.forEach(function (c) {
            var lab = svg('text', {x: 4, y: y + LABEL_ROW - 4, 'class': 'gm-row-label'}, root);
            lab.textContent = c.id + (self.answer.based_on === c.id ? '  ✓' : '');
            y += LABEL_ROW;
            c.transcripts.forEach(function (t) {
                var g = svg('g', {'class': 'gm-candidate'}, root);
                self.drawTranscript(g, t, y, {editable: false});
                y += ROW;
            });
        });
        var mineLabel = svg('text', {x: 4, y: y + LABEL_ROW - 4, 'class': 'gm-row-label gm-mine-label'}, root);
        mineLabel.textContent = this.answer.decision === 'no_gene' ? this.text('no_gene_set') : this.text('your_model');
        y += LABEL_ROW;
        this.mineTop = y;
        var rows = this.answer.transcripts.length ? this.answer.transcripts : [null];
        rows.forEach(function (t, i) {
            var g = svg('g', {'class': 'gm-mine' + (i === self.active ? ' gm-active' : '')}, root);
            var bg = svg('rect', {x: 0, y: y, width: W, height: ROW, 'class': 'gm-row-bg', 'data-row': i}, g);
            bg.addEventListener('pointerdown', function (ev) { self.onRowDown(ev, i); });
            if (t) { self.drawTranscript(g, t, y, {editable: true, active: i === self.active, index: i}); }
            y += ROW;
        });
        this.svgEl = root;
        var loading = this.stage.querySelector('.gm-loading');
        if (loading) { loading.remove(); }
        var old = this.stage.querySelector('svg');
        if (old) { this.stage.replaceChild(root, old); } else { this.stage.appendChild(root); }
    };

    // ------------------------------------------------------------ pointer

    GeneModelEditor.prototype.localX = function (ev) {
        var r = this.svgEl.getBoundingClientRect();
        return ev.clientX - r.left;
    };

    /* Follow one pointer until it is released. The listeners sit on the
       window, not the pressed element: the drawing is rebuilt on every
       move, and a removed element loses its pointer capture. */
    GeneModelEditor.prototype.drag = function (ev, move, done) {
        var id = ev.pointerId;
        function onMove(e) { if (e.pointerId === id) { move(e); } }
        function onUp(e) {
            if (e.pointerId !== id) { return; }
            window.removeEventListener('pointermove', onMove, true);
            window.removeEventListener('pointerup', onUp, true);
            window.removeEventListener('pointercancel', onUp, true);
            done(e);
        }
        window.addEventListener('pointermove', onMove, true);
        window.addEventListener('pointerup', onUp, true);
        window.addEventListener('pointercancel', onUp, true);
        this.stage.focus({preventScroll: true});
        ev.preventDefault();
    };

    GeneModelEditor.prototype.onRulerDown = function (ev) {
        var self = this;
        var startX = this.localX(ev), view = clone(this.view);
        var span = view.end - view.start;
        this.drag(ev, function (e) {
            var d = Math.round((self.localX(e) - startX) / self.width() * (span + 1));
            var start = Math.max(1, view.start - d);
            self.view = {start: start, end: start + span};
            self.render();
        }, function () { self.syncViewer(); });
    };

    GeneModelEditor.prototype.onExonDown = function (ev, row, index) {
        var self = this;
        if (row !== this.active) {
            this.active = row;
        }
        var t = this.tx();
        var e = t.exons[index];
        var x = this.localX(ev);
        var dStart = Math.abs(x - this.x(e[0])), dEnd = Math.abs(x - this.x(e[1] + 1));
        var which = Math.min(dStart, dEnd) > EDGE_PX ? null : (dStart <= dEnd ? 'start' : 'end');
        this.sel = index;
        if (!which) {
            this.render();
            this.announceExon();
            this.stage.focus({preventScroll: true});
            return;
        }
        this.edge = which;
        var before = JSON.stringify({answer: this.answer, active: this.active});
        var from = which === 'start' ? e[0] : e[1];
        var moved = false;
        this.drag(ev, function (m) {
            // The base boundary nearest the pointer: an exon starts at it, or
            // ends just before it.
            var p = self.boundary(self.localX(m)) - (which === 'end' ? 1 : 0);
            if (!m.altKey) { p = self.snap(t, index, which, p); }
            self.setEdge(t, index, which, p);
            moved = true;
            self.render();
            self.announceExon();
        }, function () {
            var to = which === 'start' ? e[0] : e[1];
            if (!moved || to === from) { self.render(); return; }
            self.pushHistory(before);
            self.edited({op: 'move_edge', exon: index + 1, edge: which, from: from, to: to});
        });
    };

    GeneModelEditor.prototype.onRowDown = function (ev, row) {
        var self = this;
        if (this.answer.transcripts.length && row !== this.active) {
            this.active = row;
            this.sel = -1;
            this.render();
            return;
        }
        var a = this.pos(this.localX(ev));
        var b = a;
        var y = this.mineTop + row * ROW;
        var ghost = null;
        this.drag(ev, function (m) {
            b = self.pos(self.localX(m));
            if (ghost) { ghost.remove(); }
            var lo = Math.min(a, b), hi = Math.max(a, b);
            ghost = svg('rect', {x: self.x(lo), y: y + ROW / 2 - 5, width: Math.max(1, self.x(hi + 1) - self.x(lo)),
                                 height: 10, 'class': 'gm-ghost'}, self.svgEl);
        }, function () {
            if (ghost) { ghost.remove(); }
            var lo = Math.max(1, Math.min(a, b)), hi = Math.max(1, a, b);
            if (hi > lo) { self.insertExon([lo, hi]); } else { self.sel = -1; self.render(); }
        });
    };

    // ------------------------------------------------------------- checks

    GeneModelEditor.prototype.scheduleCheck = function () {
        var self = this;
        clearTimeout(this._checkTimer);
        this._checkTimer = setTimeout(function () { self.runChecks(); }, 400);
    };

    GeneModelEditor.prototype.runChecks = function () {
        var self = this;
        var token = ++this._checkToken;
        if (!this.answer.transcripts.length) { this.checks = {}; this.renderChecks(null); return; }
        var instance = document.getElementById('instance_id');
        fetch('/api/gene_model/check', {
            method: 'POST', credentials: 'same-origin',
            headers: {'Content-Type': 'application/json'},
            // The history is not checked; it can be a thousand entries.
            body: JSON.stringify({schema: this.cfg.schema, instance_id: instance ? instance.value : '',
                                  answer: Object.assign({}, this.answer, {
                                      edits: [],
                                      transcripts: this.answer.transcripts.filter(function (t) {
                                          return t.exons.length;
                                      })})})
        }).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (body) {
                if (!r.ok) { throw new Error(body.error || ('HTTP ' + r.status)); }
                return body;
            });
        }).then(function (body) {
            if (token !== self._checkToken) { return; }
            self.checks = {};
            (body.transcripts || []).forEach(function (c) { self.checks[c.id] = c; });
            self.renderChecks(body);
        }).catch(function (err) {
            if (token !== self._checkToken) { return; }
            self.checksEl.replaceChildren();
            var p = document.createElement('p');
            p.className = 'gm-error';
            p.textContent = self.text('checks_failed', {error: err.message});
            self.checksEl.appendChild(p);
        });
    };

    GeneModelEditor.prototype.renderChecks = function (body) {
        var self = this;
        var el = this.checksEl;
        el.replaceChildren();
        this.root.querySelector('.gm-checks').hidden = !body;
        if (!body) { return; }
        if (!body.reference) {
            var note = document.createElement('p');
            note.className = 'gm-note';
            note.textContent = this.text('no_reference');
            el.appendChild(note);
        }
        (body.transcripts || []).forEach(function (c, i) {
            var block = document.createElement('div');
            block.className = 'gm-check';
            var head = document.createElement('p');
            head.className = 'gm-check-head';
            head.textContent = self.text('isoform', {n: i + 1}) + ' (' + c.id + ')' +
                (c.protein_length !== undefined ? ': ' + self.text('protein', {n: c.protein_length}) : '');
            block.appendChild(head);
            if (!c.issues.length) {
                var ok = document.createElement('p');
                ok.className = 'gm-ok';
                ok.textContent = self.text('checks_none');
                block.appendChild(ok);
            } else {
                var ul = document.createElement('ul');
                c.issues.forEach(function (issue) {
                    var li = document.createElement('li');
                    li.className = 'gm-issue gm-level-' + issue.level;
                    var tag = document.createElement('strong');
                    tag.textContent = issue.label + ' ';
                    li.appendChild(tag);
                    li.appendChild(document.createTextNode(issue.text));
                    ul.appendChild(li);
                });
                block.appendChild(ul);
            }
            el.appendChild(block);
        });
    };

    // --------------------------------------------------------------- boot

    function boot() {
        document.querySelectorAll('.gene-model-container').forEach(function (root) {
            if (root._gmEditor) { return; }
            try {
                root._gmEditor = new GeneModelEditor(root);
                root._gmEditor.init();
            } catch (e) {
                console.error('[gene_model] the editor failed to start', e);
            }
        });
    }

    window.GeneModelEditor = GeneModelEditor;
    if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', boot); }
    else { boot(); }
})();
