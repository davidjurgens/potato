/*
 * web_replay: mark time ranges and moments on a replayed web session.
 *
 * The answer is one JSON value in the container's .annotation-data-input:
 *   {segments: [{id, start_ms, end_ms, label}], next_id: n}
 * Times are milliseconds from the start of the recording; a moment has
 * start_ms == end_ms. Ids are never reused for the item.
 *
 * The recording is replayed in /web_replay/frame (see web-replay-frame.js and
 * schemas/web_replay.py): this page fetches the item, hands the frame the
 * events, and hears the playback time back. Every message is checked to come
 * from that frame on this origin.
 */
(function () {
    'use strict';

    function fetchItem() {
        var url = window.potatoUrl ? window.potatoUrl('/api/instance_data') : '/api/instance_data';
        return fetch(url, {credentials: 'same-origin'}).then(function (r) {
            if (!r.ok) { throw new Error('instance data ' + r.status); }
            return r.json();
        });
    }

    /* The rrweb events from an item field: a list, a JSON string of one, or
       an object with an `events` list. null when there are none. */
    function readEvents(raw) {
        if (typeof raw === 'string') {
            try { raw = JSON.parse(raw); } catch (e) { return null; }
        }
        if (raw && !Array.isArray(raw) && Array.isArray(raw.events)) { raw = raw.events; }
        if (!Array.isArray(raw) || raw.length < 2) { return null; }
        var ok = raw.every(function (e) { return e && typeof e === 'object' && typeof e.timestamp === 'number'; });
        // A full snapshot (type 2) is the page itself; without one the
        // player is empty.
        var page = raw.some(function (e) { return e && e.type === 2; });
        return ok && page ? raw : null;
    }

    function clock(ms) {
        ms = Math.max(0, Math.round(ms || 0));
        var m = Math.floor(ms / 60000);
        var s = (ms % 60000) / 1000;
        return m + ':' + (s < 10 ? '0' : '') + s.toFixed(1);
    }

    function WebReplay(root) {
        this.root = root;
        this.cfg = {};
        try { this.cfg = JSON.parse(root.getAttribute('data-wr-config') || '{}'); } catch (e) { this.cfg = {}; }
        this.t = this.cfg.texts || {};
        this.labels = this.cfg.labels || [];
        this.color = Object.create(null);
        this.labels.forEach(function (l) { this.color[l.name] = l.color; }, this);
        this.input = root.querySelector('.annotation-data-input');
        this.frame = root.querySelector('.wr-frame');
        this.track = root.querySelector('.wr-track');
        this.nowMarker = root.querySelector('.wr-track-now');
        this.timeEl = root.querySelector('.wr-time');
        this.palette = root.querySelector('.wr-palette');
        this.status = root.querySelector('.wr-status');
        this.list = root.querySelector('.wr-list');
        this.answer = {segments: [], next_id: 1};
        this.active = this.labels.length ? this.labels[0].name : '';
        this.now = 0;
        this.total = 0;
        this.pendingStart = null;
        this.events = null;
    }

    WebReplay.prototype.restore = function () {
        var h = this.input;
        if (!h || !h.value) { return; }
        if (h.getAttribute('data-server-set') !== 'true' && h.getAttribute('data-modified') !== 'true') { return; }
        try {
            var a = JSON.parse(h.value);
            this.storedUnreadable = !!(a && a.unreadable);
            var top = 0;
            var self = this;
            (a && Array.isArray(a.segments) ? a.segments : []).forEach(function (s) {
                if (!s || typeof s !== 'object') { return; }
                var start = Number(s.start_ms), end = Number(s.end_ms);
                if (!isFinite(start) || !isFinite(end) || !s.id) { return; }
                self.answer.segments.push({id: String(s.id), start_ms: start, end_ms: end, label: String(s.label || '')});
                var m = /^seg-(\d+)$/.exec(String(s.id));
                if (m) { top = Math.max(top, parseInt(m[1], 10)); }
            });
            var next = parseInt(a && a.next_id, 10);
            this.answer.next_id = Math.max(isFinite(next) ? next : 1, top + 1);
        } catch (e) { console.error('[web_replay] stored answer unreadable', e); }
    };

    WebReplay.prototype.write = function () {
        var h = this.input;
        if (!h) { return; }
        h.value = JSON.stringify(this.answer);
        h.setAttribute('data-modified', 'true');
        h.dispatchEvent(new Event('change', {bubbles: true}));
        h.dispatchEvent(new Event('input', {bubbles: true}));
    };

    WebReplay.prototype.say = function (text) { if (this.status) { this.status.textContent = text; } };

    WebReplay.prototype.post = function (msg) {
        if (this.frame && this.frame.contentWindow) {
            this.frame.contentWindow.postMessage(Object.assign({source: 'potato-web-replay'}, msg), window.location.origin);
        }
    };

    WebReplay.prototype.init = function () {
        var self = this;
        this.restore();
        this.renderPalette();
        this.renderList();
        this.root.addEventListener('click', function (e) {
            var b = e.target.closest && e.target.closest('[data-wr-action], [data-wr-label]');
            if (!b || !self.root.contains(b)) { return; }
            if (b.hasAttribute('data-wr-label')) { self.setActive(b.getAttribute('data-wr-label')); return; }
            var a = b.getAttribute('data-wr-action');
            if (a === 'start') { self.startSegment(); }
            else if (a === 'end') { self.endSegment(); }
            else if (a === 'moment') { self.addSegment(self.now, self.now); }
            else if (a === 'cancel') { self.cancelSegment(); }
            else if (a === 'toggle') { self.post({type: self.playing ? 'pause' : 'play'}); }
        });
        window.addEventListener('message', function (ev) {
            if (ev.origin !== window.location.origin || !self.frame || ev.source !== self.frame.contentWindow) { return; }
            var d = ev.data;
            if (!d || typeof d !== 'object' || d.source !== 'potato-web-replay') { return; }
            if (d.type === 'hello' && self.events) { self.post({type: 'load', events: self.events}); }
            else if (d.type === 'ready') {
                self.total = Number(d.total) || 0;
                self.say(self.t.select_label ? self.t.select_label + ' ' + self.active : '');
                self.showTime();
                self.renderTrack();
            } else if (d.type === 'time' && typeof d.t === 'number') {
                self.now = self.clamp(d.t);
                self.showTime();
            } else if (d.type === 'state') {
                self.playing = !!d.playing;
                var tb = self.root.querySelector('[data-wr-action="toggle"]');
                if (tb) {
                    tb.textContent = self.playing ? (self.t.pause || 'Pause') : (self.t.play || 'Play');
                    tb.setAttribute('aria-pressed', self.playing ? 'true' : 'false');
                }
            } else if (d.type === 'error') {
                self.say(self.t.no_recording || 'This item has no recording.');
            }
        });
        if (this.track) {
            this.track.addEventListener('click', function (e) {
                if (!self.total) { return; }
                var r = self.track.getBoundingClientRect();
                self.seek((e.clientX - r.left) / r.width * self.total);
            });
            // The track is a slider: arrows step a second, Page keys five,
            // Home and End go to the ends.
            this.track.addEventListener('keydown', function (e) {
                var step = {ArrowRight: 1000, ArrowUp: 1000, ArrowLeft: -1000, ArrowDown: -1000,
                            PageUp: 5000, PageDown: -5000}[e.key];
                if (step !== undefined) { self.seek(self.now + step); }
                else if (e.key === 'Home') { self.seek(0); }
                else if (e.key === 'End') { self.seek(self.total); }
                else { return; }
                e.preventDefault();
                e.stopPropagation();
            });
        }
        fetchItem().then(function (item) {
            self.events = readEvents((item || {})[self.cfg.eventsField || 'events']);
            if (!self.events) {
                self.say(self.t.no_recording || 'This item has no recording.');
                self.frame.hidden = true;
                self.setActionsDisabled(true);
                // Record why, unless something is stored: a required item
                // can then be passed, and the export says why it is empty.
                if (!self.answer.segments.length && self.input) {
                    self.input.value = JSON.stringify({segments: [], next_id: 1, unreadable: 'no_recording'});
                    self.input.setAttribute('data-modified', 'true');
                    self.input.dispatchEvent(new Event('change', {bubbles: true}));
                }
                return;
            }
            // Replayable now, though an earlier visit found no recording.
            if (self.storedUnreadable) { self.write(); }
            // The frame announces itself once its script runs; the events go
            // then, so a slow frame does not miss them.
            self.frame.src = self.frame.getAttribute('data-src');
        }).catch(function (err) {
            console.error('[web_replay]', err);
            self.say(self.t.no_recording || 'This item has no recording.');
        });
    };

    WebReplay.prototype.clamp = function (t) {
        t = Number(t) || 0;
        return Math.max(0, this.total ? Math.min(t, this.total) : t);
    };

    WebReplay.prototype.seek = function (t) {
        t = this.clamp(t);
        this.now = t;               // at once, so a keyboard user hears it
        this.showTime();
        this.post({type: 'seek', t: t});
    };

    WebReplay.prototype.setActionsDisabled = function (off) {
        this.root.querySelectorAll('[data-wr-action]').forEach(function (b) { b.disabled = off; });
    };

    WebReplay.prototype.showTime = function () {
        if (this.timeEl) { this.timeEl.textContent = clock(this.now); }
        if (this.track) {
            this.track.setAttribute('aria-valuemax', String(Math.round(this.total)));
            this.track.setAttribute('aria-valuenow', String(Math.round(this.now)));
            this.track.setAttribute('aria-valuetext', clock(this.now) + ' / ' + clock(this.total));
        }
        if (this.nowMarker && this.total) {
            this.nowMarker.style.left = Math.min(100, Math.max(0, this.now / this.total * 100)) + '%';
        }
    };

    WebReplay.prototype.setActive = function (name) {
        this.active = name;
        this.renderPalette();
        this.say((this.t.select_label || 'Label for new segments:') + ' ' + name);
    };

    WebReplay.prototype.renderPalette = function () {
        var p = this.palette;
        if (!p) { return; }
        p.textContent = '';
        var self = this;
        this.labels.forEach(function (l) {
            var b = document.createElement('button');
            b.type = 'button';
            b.className = 'wr-btn';
            b.setAttribute('data-wr-label', l.name);
            b.setAttribute('aria-pressed', l.name === self.active ? 'true' : 'false');
            var sw = document.createElement('span');
            sw.className = 'wr-swatch';
            sw.style.background = l.color;
            sw.setAttribute('aria-hidden', 'true');
            b.appendChild(sw);
            b.appendChild(document.createTextNode(l.name));
            p.appendChild(b);
        });
    };

    WebReplay.prototype.startSegment = function () {
        this.pendingStart = this.now;
        this.root.querySelector('[data-wr-action="end"]').disabled = false;
        this.root.querySelector('[data-wr-action="cancel"]').hidden = false;
        this.root.querySelector('[data-wr-action="start"]').disabled = true;
        this.say((this.t.pending || 'Segment started at') + ' ' + clock(this.pendingStart));
        this.renderTrack();
    };

    WebReplay.prototype.cancelSegment = function () {
        this.pendingStart = null;
        this.root.querySelector('[data-wr-action="end"]').disabled = true;
        this.root.querySelector('[data-wr-action="cancel"]').hidden = true;
        this.root.querySelector('[data-wr-action="start"]').disabled = false;
        this.say('');
        this.renderTrack();
    };

    WebReplay.prototype.endSegment = function () {
        if (this.pendingStart === null) { return; }
        var a = this.pendingStart, b = this.now;
        this.cancelSegment();
        this.addSegment(Math.min(a, b), Math.max(a, b));
    };

    WebReplay.prototype.addSegment = function (start, end) {
        var seg = {id: 'seg-' + this.answer.next_id, start_ms: Math.round(this.clamp(start)),
                   end_ms: Math.round(this.clamp(end)), label: this.active};
        this.answer.next_id += 1;
        this.answer.segments.push(seg);
        this.write();
        this.renderList();
        this.renderTrack();
        this.say((seg.label || '') + ' ' + clock(seg.start_ms) + (seg.end_ms !== seg.start_ms ? '–' + clock(seg.end_ms) : ''));
    };

    WebReplay.prototype.sorted = function () {
        return this.answer.segments.slice().sort(function (x, y) { return x.start_ms - y.start_ms || x.end_ms - y.end_ms; });
    };

    WebReplay.prototype.renderTrack = function () {
        var tr = this.track;
        if (!tr) { return; }
        tr.querySelectorAll('.wr-track-seg').forEach(function (e) { e.remove(); });
        if (!this.total) { return; }
        var self = this;
        var bars = this.sorted();
        if (this.pendingStart !== null) { bars.push({start_ms: this.pendingStart, end_ms: this.pendingStart, pending: true}); }
        bars.forEach(function (s) {
            var d = document.createElement('div');
            d.className = 'wr-track-seg' + (s.start_ms === s.end_ms ? ' wr-track-moment' : '') + (s.pending ? ' wr-track-pending' : '');
            d.style.left = (s.start_ms / self.total * 100) + '%';
            d.style.width = s.start_ms === s.end_ms ? '' : ((s.end_ms - s.start_ms) / self.total * 100) + '%';
            if (!s.pending) { d.style.background = self.color[s.label] || '#71717a'; }
            tr.insertBefore(d, self.nowMarker);
        });
    };

    WebReplay.prototype.renderList = function () {
        var self = this;
        var list = this.list;
        if (!list) { return; }
        list.textContent = '';
        var segs = this.sorted();
        if (!segs.length) {
            var p = document.createElement('p');
            p.className = 'wr-empty';
            p.textContent = this.t.none_yet || 'Nothing marked yet.';
            list.appendChild(p);
            return;
        }
        var table = document.createElement('table');
        table.className = 'wr-table';
        segs.forEach(function (s) {
            var span = clock(s.start_ms) + (s.end_ms !== s.start_ms ? ' – ' + clock(s.end_ms) : '');
            var tr = document.createElement('tr');
            var th = document.createElement('th');
            th.scope = 'row';
            th.textContent = span;
            var tdLabel = document.createElement('td');
            var sel = document.createElement('select');
            sel.className = 'wr-select';
            sel.setAttribute('aria-label', (self.t.label || 'Label') + ' ' + span);
            var none = document.createElement('option');
            none.value = '';
            none.textContent = self.t.unlabeled || 'No label';
            sel.appendChild(none);
            self.labels.forEach(function (l) {
                var o = document.createElement('option');
                o.value = l.name;
                o.textContent = l.name;
                sel.appendChild(o);
            });
            sel.value = s.label || '';
            sel.addEventListener('change', function () {
                s.label = sel.value;
                self.write();
                self.renderTrack();
            });
            tdLabel.appendChild(sel);
            var tdAct = document.createElement('td');
            var play = document.createElement('button');
            play.type = 'button';
            play.className = 'wr-btn';
            play.textContent = self.t.play_from || 'Play from here';
            play.setAttribute('aria-label', (self.t.play_from || 'Play from here') + ': ' + span);
            play.addEventListener('click', function () {
                self.now = self.clamp(s.start_ms);
                self.post({type: 'seek', t: self.now, play: true});
            });
            var del = document.createElement('button');
            del.type = 'button';
            del.className = 'wr-btn';
            del.textContent = self.t.delete || 'Delete';
            del.setAttribute('aria-label', (self.t.delete || 'Delete') + ': ' + span);
            del.addEventListener('click', function () {
                self.answer.segments = self.answer.segments.filter(function (x) { return x.id !== s.id; });
                self.write();
                self.renderList();
                self.renderTrack();
            });
            tdAct.appendChild(play);
            tdAct.appendChild(del);
            tr.appendChild(th);
            tr.appendChild(tdLabel);
            tr.appendChild(tdAct);
            table.appendChild(tr);
        });
        list.appendChild(table);
    };

    function boot() {
        document.querySelectorAll('.web-replay-container').forEach(function (root) {
            if (root._wrReplay) { return; }
            try {
                root._wrReplay = new WebReplay(root);
                root._wrReplay.init();
            } catch (e) {
                console.error('[web_replay] failed to start', e);
            }
        });
    }

    window.PotatoWebReplay = {WebReplay: WebReplay, readEvents: readEvents, clock: clock, boot: boot};
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = {readEvents: readEvents, clock: clock};
    }
    if (typeof document !== 'undefined') {
        if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', boot); }
        else { boot(); }
    }
})();
