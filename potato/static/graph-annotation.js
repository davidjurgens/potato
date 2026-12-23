/*
 * graph_annotation: label the nodes and edges of a graph, and add edges.
 *
 * The answer is one JSON value in the container's .annotation-data-input:
 *   {nodes: {id: label},
 *    edges: {key: {label, source, target}},
 *    added_edges: [{id, source, target, label}],
 *    next_added: n}
 * An item edge is keyed by its `id`; an edge without one is keyed "@<index>"
 * (its place in the item's list). Each edge label carries its source and
 * target, so a reader can check it against the item. Added edges are numbered
 * added-1, added-2, ... and a number is never reused for the item, so an
 * exported id always names the same edge. `label` is "" on an added edge the
 * annotator has not labelled yet, and absent when the scheme has no edge
 * labels (the edge is then the whole answer).
 *
 * The graph comes from the item (/api/instance_data, field `graphField`) in
 * node-link form, `edges` or `links`. Cytoscape.js
 * (static/vendor/cytoscape-3.35.1, MIT) draws it and is loaded once, when the
 * first graph boots. The list under the drawing sets the same labels with
 * menus and adds edges with two menus: the keyboard and screen-reader way in,
 * since a canvas is neither.
 */
(function () {
    'use strict';

    var LIB = '/static/vendor/cytoscape-3.35.1/cytoscape.min.js';
    var loading = null;
    var FIT_MAX_ZOOM = 1.25;

    function loadCytoscape() {
        if (window.cytoscape) { return Promise.resolve(window.cytoscape); }
        if (loading) { return loading; }
        loading = new Promise(function (resolve, reject) {
            var s = document.createElement('script');
            s.src = LIB;
            s.async = true;
            s.onload = function () {
                if (window.cytoscape) { resolve(window.cytoscape); } else { reject(new Error('cytoscape did not load')); }
            };
            s.onerror = function () { loading = null; reject(new Error('Could not load ' + LIB)); };
            document.head.appendChild(s);
        });
        return loading;
    }

    function fetchItem() {
        var url = window.potatoUrl ? window.potatoUrl('/api/instance_data') : '/api/instance_data';
        return fetch(url, {credentials: 'same-origin'}).then(function (r) {
            if (!r.ok) { throw new Error('instance data ' + r.status); }
            return r.json();
        });
    }

    function str(v) { return v === null || v === undefined ? '' : String(v); }

    function caption(v, fallback) {
        if (v === undefined || v === null) { return fallback; }
        if (typeof v === 'object') { return fallback; }
        return String(v);
    }

    /* {nodes: [{id, caption, x?, y?}], edges: [{key, source, target, caption}],
        problems: {dangling, dupNodes, dupEdgeIds}} from a node-link value, or
       null when it is not one. Mirrors graph_problems() in
       schemas/graph_annotation.py, which warns about the same at boot. */
    function parseGraph(raw, captionField) {
        if (typeof raw === 'string') {
            try { raw = JSON.parse(raw); } catch (e) { return null; }
        }
        if (!raw || typeof raw !== 'object' || !Array.isArray(raw.nodes)) { return null; }
        var problems = {dangling: 0, dupNodes: 0, dupEdgeIds: 0};
        // The server converts every format to node-link JSON, and says why
        // when it could not.
        if (raw.error) { return {nodes: [], edges: [], problems: problems, error: String(raw.error)}; }
        // Prototype-free: an id such as "constructor" or "__proto__" is data.
        var ids = Object.create(null);
        var nodes = [];
        raw.nodes.forEach(function (n) {
            if (!n || typeof n !== 'object' || n.id === undefined || n.id === null) { return; }
            var id = str(n.id);
            if (ids[id]) { problems.dupNodes += 1; return; }
            ids[id] = true;
            var node = {id: id, caption: caption(n[captionField], id), attrs: attrsOf(n, ['id', 'x', 'y'])};
            if (typeof n.x === 'number' && typeof n.y === 'number' && isFinite(n.x) && isFinite(n.y)) {
                node.x = n.x;
                node.y = n.y;
            }
            nodes.push(node);
        });
        var list = Array.isArray(raw.edges) ? raw.edges : (Array.isArray(raw.links) ? raw.links : []);
        // Explicit ids first, so a position key can never take one.
        var taken = Object.create(null);
        list.forEach(function (e) {
            if (e && typeof e === 'object' && e.id !== undefined && e.id !== null) { taken[str(e.id)] = true; }
        });
        var used = Object.create(null);
        var edges = [];
        list.forEach(function (e, i) {
            if (!e || typeof e !== 'object') { return; }
            var s = str(e.source), t = str(e.target);
            if (!ids[s] || !ids[t]) { problems.dangling += 1; return; }
            var key;
            if (e.id !== undefined && e.id !== null && !used[str(e.id)]) {
                key = str(e.id);
            } else {
                if (e.id !== undefined && e.id !== null) { problems.dupEdgeIds += 1; }
                key = '@' + i;
                while (taken[key] || used[key]) { key += "'"; }
            }
            used[key] = true;
            edges.push({key: key, source: s, target: t, caption: caption(e.label, ''),
                        attrs: attrsOf(e, ['id', 'source', 'target'])});
        });
        return {nodes: nodes, edges: edges, problems: problems,
                directed: typeof raw.directed === 'boolean' ? raw.directed : null};
    }

    /* An element's attributes for the details panel: the server's `attrs`
       object when there is one, else its other scalar fields. */
    function attrsOf(rec, skip) {
        var out = [];
        var src = rec.attrs && typeof rec.attrs === 'object' && !Array.isArray(rec.attrs) ? rec.attrs : rec;
        Object.keys(src).forEach(function (k) {
            var v = src[k];
            if (skip.indexOf(k) >= 0 || k === 'attrs' || v === null || typeof v === 'object') { return; }
            out.push([k, String(v)]);
        });
        if (src !== rec && rec.label !== undefined && rec.label !== null) { out.unshift(['label', String(rec.label)]); }
        return out;
    }

    function GraphAnnotation(root) {
        this.root = root;
        this.cfg = {};
        try { this.cfg = JSON.parse(root.getAttribute('data-gr-config') || '{}'); } catch (e) { this.cfg = {}; }
        this.t = this.cfg.texts || {};
        this.input = root.querySelector('.annotation-data-input');
        this.stage = root.querySelector('.gr-stage');
        this.palette = root.querySelector('.gr-palette');
        this.status = root.querySelector('.gr-status');
        this.listBody = root.querySelector('.gr-list-body');
        this.answer = {nodes: Object.create(null), edges: Object.create(null), added_edges: [], next_added: 1};
        this.cy = null;
        this.graph = null;
        this.mode = 'label';
        this.pendingSource = null;
        this.selected = null;          // {kind: 'node' | 'edge', id, added}
        this.nodeColor = Object.create(null);
        this.edgeColor = Object.create(null);
        this.hasEdgeLabels = (this.cfg.edgeLabels || []).length > 0;
        (this.cfg.nodeLabels || []).forEach(function (l) { this.nodeColor[l.name] = l.color; }, this);
        (this.cfg.edgeLabels || []).forEach(function (l) { this.edgeColor[l.name] = l.color; }, this);
    }

    /* The stored answer counts only when the server set it or this page
       wrote it: browsers restore hidden inputs across reloads. */
    GraphAnnotation.prototype.restore = function () {
        var h = this.input;
        if (!h || !h.value) { return; }
        if (h.getAttribute('data-server-set') !== 'true' && h.getAttribute('data-modified') !== 'true') { return; }
        try {
            var a = JSON.parse(h.value);
            if (!a || typeof a !== 'object') { return; }
            this.storedUnreadable = !!a.unreadable;
            var self = this;
            if (a.nodes && typeof a.nodes === 'object' && !Array.isArray(a.nodes)) {
                Object.keys(a.nodes).forEach(function (k) {
                    if (typeof a.nodes[k] === 'string') { self.answer.nodes[k] = a.nodes[k]; }
                });
            }
            if (a.edges && typeof a.edges === 'object' && !Array.isArray(a.edges)) {
                Object.keys(a.edges).forEach(function (k) {
                    var v = a.edges[k];
                    // An answer written before labels carried their ends is a bare string.
                    var label = typeof v === 'string' ? v : (v && typeof v.label === 'string' ? v.label : '');
                    if (label) { self.answer.edges[k] = {label: label}; }
                });
            }
            var top = 0;
            (Array.isArray(a.added_edges) ? a.added_edges : []).forEach(function (e) {
                if (!e || typeof e !== 'object' || !e.id || !e.source || !e.target) { return; }
                var edge = {id: str(e.id), source: str(e.source), target: str(e.target)};
                if (self.hasEdgeLabels) { edge.label = str(e.label); }
                self.answer.added_edges.push(edge);
                var m = /^added-(\d+)$/.exec(edge.id);
                if (m) { top = Math.max(top, parseInt(m[1], 10)); }
            });
            var next = parseInt(a.next_added, 10);
            this.answer.next_added = Math.max(isFinite(next) ? next : 1, top + 1);
        } catch (e) { console.error('[graph_annotation] stored answer unreadable', e); }
    };

    GraphAnnotation.prototype.write = function () {
        var h = this.input;
        if (!h) { return; }
        var byKey = Object.create(null);
        (this.graph ? this.graph.edges : []).forEach(function (e) { byKey[e.key] = e; });
        var edges = Object.create(null);
        var self = this;
        Object.keys(this.answer.edges).forEach(function (k) {
            var e = byKey[k];
            var out = {label: self.answer.edges[k].label};
            if (e) { out.source = e.source; out.target = e.target; }
            edges[k] = out;
        });
        h.value = JSON.stringify({nodes: this.answer.nodes, edges: edges,
                                  added_edges: this.answer.added_edges, next_added: this.answer.next_added});
        h.setAttribute('data-modified', 'true');
        h.dispatchEvent(new Event('change', {bubbles: true}));
        h.dispatchEvent(new Event('input', {bubbles: true}));
    };

    GraphAnnotation.prototype.say = function (text) {
        if (this.status) { this.status.textContent = text; }
    };

    GraphAnnotation.prototype.init = function () {
        var self = this;
        this.restore();
        var findBox = this.root.querySelector('.gr-find');
        if (findBox) {
            // Enter only: a `change` listener ran again when the box lost focus
            // to a palette click, and rebuilt the palette under the click.
            findBox.addEventListener('keydown', function (e) {
                if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); self.find(findBox.value); }
            });
        }
        this.root.addEventListener('click', function (e) {
            var btn = e.target.closest && e.target.closest('[data-gr-action], [data-gr-label]');
            if (!btn || !self.root.contains(btn)) { return; }
            if (btn.hasAttribute('data-gr-label')) {
                self.applyLabel(btn.getAttribute('data-gr-label'));
                return;
            }
            var action = btn.getAttribute('data-gr-action');
            if (action === 'fit') { self.fit(); }
            if (action === 'add_edge') { self.setMode(self.mode === 'add' ? 'label' : 'add'); }
            if (action === 'delete_edge') { self.deleteSelectedEdge(); }
        });
        Promise.all([loadCytoscape(), fetchItem()]).then(function (res) {
            var item = res[1] || {};
            var graph = parseGraph(item[self.cfg.graphField], self.cfg.captionField || 'label');
            if (!graph || !graph.nodes.length) {
                self.setToolsHidden(true);
                self.stage.textContent = '';
                var p = document.createElement('p');
                p.className = 'gr-loading';
                p.textContent = graph && graph.error
                    ? (self.t.bad_graph || "This item's graph could not be read:") + ' ' + graph.error
                    : (self.t.no_graph || 'This item has no graph.');
                self.say(p.textContent);
                self.stage.appendChild(p);
                self.markUnreadable();
                return;
            }
            self.graph = graph;
            var tooLarge = graph.nodes.length + graph.edges.length > (self.cfg.maxElements || 3000);
            if (tooLarge) {
                // The list still labels and adds; the tools act on a drawing.
                self.setToolsHidden(true);
                self.stage.textContent = '';
                var big = document.createElement('p');
                big.className = 'gr-loading';
                big.textContent = self.t.too_large || 'This graph is too large to draw.';
                self.stage.appendChild(big);
                var list = self.root.querySelector('.gr-list');
                if (list) { list.open = true; }
            } else {
                self.draw(res[0], graph);
            }
            self.renderList();
            self.reportProblems(graph.problems);
            // Drawn now, though an earlier visit could not: drop the marker.
            if (self.storedUnreadable) { self.write(); }
        }).catch(function (err) {
            console.error('[graph_annotation]', err);
            self.setToolsHidden(true);
            self.stage.textContent = (self.t.no_graph || 'This item has no graph.') + ' (' + err.message + ')';
        });
    };

    /* The item's graph cannot be shown. Unless something is already stored,
       record that as the answer, so a required item can be passed and the
       export says why it is empty. */
    GraphAnnotation.prototype.markUnreadable = function () {
        var a = this.answer;
        if (Object.keys(a.nodes).length || Object.keys(a.edges).length || a.added_edges.length || !this.input) { return; }
        this.input.value = JSON.stringify({nodes: {}, edges: {}, added_edges: [], unreadable: 'no_graph'});
        this.input.setAttribute('data-modified', 'true');
        this.input.dispatchEvent(new Event('change', {bubbles: true}));
    };

    GraphAnnotation.prototype.setToolsHidden = function (hidden) {
        this.root.querySelectorAll('.gr-toolbar [data-gr-action]').forEach(function (b) { b.hidden = hidden; });
    };

    /* Parts of the item the page could not use, said once in the status line
       (the server logs the same at boot). */
    GraphAnnotation.prototype.reportProblems = function (p) {
        if (!p) { return; }
        var parts = [];
        if (p.dangling) { parts.push(p.dangling + ' ' + (this.t.skipped_dangling || 'edges to missing nodes')); }
        if (p.dupNodes) { parts.push(p.dupNodes + ' ' + (this.t.skipped_dup_nodes || 'repeated node ids')); }
        if (p.dupEdgeIds) { parts.push(p.dupEdgeIds + ' ' + (this.t.skipped_dup_edges || 'repeated edge ids')); }
        if (parts.length) {
            this.problemText = (this.t.skipped || 'Part of this graph could not be used:') + ' ' + parts.join(', ');
            this.say(this.problemText);
        }
    };

    GraphAnnotation.prototype.addedElements = function (graph) {
        var known = Object.create(null);
        graph.nodes.forEach(function (n) { known[n.id] = true; });
        return this.answer.added_edges.filter(function (e) { return known[e.source] && known[e.target]; })
            .map(function (e) {
                return {group: 'edges', data: {id: 'a:' + e.id, ekey: e.id, added: true, source: 'n:' + e.source,
                                                target: 'n:' + e.target, caption: ''}};
            });
    };

    /* The item's own nodes and edges: the layout runs on these alone, so
       adding an edge never moves the graph on the next visit. */
    GraphAnnotation.prototype.elements = function (graph) {
        var els = [];
        graph.nodes.forEach(function (n) {
            var el = {group: 'nodes', data: {id: 'n:' + n.id, nid: n.id, caption: n.caption}};
            if (n.x !== undefined) { el.position = {x: n.x, y: n.y}; }
            els.push(el);
        });
        graph.edges.forEach(function (e) {
            els.push({group: 'edges', data: {id: 'e:' + e.key, ekey: e.key, source: 'n:' + e.source,
                                              target: 'n:' + e.target, caption: e.caption}});
        });
        return els;
    };

    /* cose's defaults (ideal edge length 32) pack a small graph so tightly
       that edge captions run over the nodes; give edges room for a caption.
       Every node starts on a circle in item order and cose does not
       randomize, so an item is laid out the same way on every visit. */
    GraphAnnotation.prototype.layoutOptions = function (name) {
        var opts = {name: name, animate: false, padding: 24, fit: true};
        if (name === 'cose') {
            opts.idealEdgeLength = function () { return 140; };
            opts.nodeRepulsion = function () { return 600000; };
            opts.nodeOverlap = 20;
            opts.componentSpacing = 100;
            opts.randomize = false;
        } else if (name === 'breadthfirst' || name === 'grid' || name === 'circle' || name === 'concentric') {
            opts.spacingFactor = 1.4;
        }
        return opts;
    };

    GraphAnnotation.prototype.fit = function () {
        if (!this.cy) { return; }
        this.cy.fit(undefined, 24);
        if (this.cy.zoom() > FIT_MAX_ZOOM) {
            this.cy.zoom(FIT_MAX_ZOOM);
            this.cy.center();
        }
    };

    GraphAnnotation.prototype.draw = function (cytoscape, graph) {
        var self = this;
        this.stage.textContent = '';
        // The scheme's setting, else the input's own direction.
        var directed = typeof this.cfg.directed === 'boolean' ? this.cfg.directed
            : (graph.directed !== null && graph.directed !== undefined ? graph.directed : true);
        // `preset` uses each node's x and y; without them for every node,
        // a grid is the only layout that cannot pile nodes on one spot.
        var preset = this.cfg.layout === 'preset';
        if (preset && !graph.nodes.every(function (n) { return n.x !== undefined; })) { preset = false; }
        var layoutName = preset ? 'preset' : (this.cfg.layout === 'preset' ? 'grid' : (this.cfg.layout || 'cose'));
        var els = this.elements(graph);
        if (layoutName === 'cose') {
            // A fixed start for cose: a circle in item order.
            var count = graph.nodes.length;
            var r = 60 * Math.max(1, Math.sqrt(count));
            var at = Object.create(null);
            graph.nodes.forEach(function (n, i) {
                at[n.id] = {x: r * Math.cos(2 * Math.PI * i / count), y: r * Math.sin(2 * Math.PI * i / count)};
            });
            els.forEach(function (el) { if (el.group === 'nodes') { el.position = at[el.data.nid]; } });
        }
        this.cy = cytoscape({
            container: this.stage,
            elements: els,
            boxSelectionEnabled: false,
            style: [
                {selector: 'node', style: {
                    'label': 'data(caption)', 'font-size': 11, 'text-valign': 'bottom', 'text-margin-y': 4,
                    'color': '#27272a', 'text-outline-color': '#ffffff', 'text-outline-width': 2,
                    'background-color': '#a1a1aa', 'border-width': 1, 'border-color': '#52525b',
                    'width': 22, 'height': 22}},
                {selector: 'node[labelColor]', style: {'background-color': 'data(labelColor)'}},
                {selector: 'edge', style: {
                    'width': 2, 'line-color': '#a1a1aa', 'line-style': 'dashed',
                    'curve-style': 'bezier', 'target-arrow-shape': directed ? 'triangle' : 'none',
                    'target-arrow-color': '#a1a1aa', 'label': 'data(caption)', 'font-size': 9,
                    'color': '#52525b', 'text-rotation': 'autorotate', 'text-background-color': '#ffffff',
                    'text-background-opacity': 0.8}},
                {selector: 'edge[labelColor]', style: {'line-color': 'data(labelColor)',
                    'target-arrow-color': 'data(labelColor)', 'line-style': 'solid'}},
                {selector: 'edge[?added]', style: {'width': 3, 'line-style': 'solid'}},
                {selector: ':selected', style: {'overlay-color': '#6d28d9', 'overlay-opacity': 0.25,
                    'overlay-padding': 6}},
                {selector: '.gr-source', style: {'border-width': 3, 'border-color': '#6d28d9'}},
            ],
            layout: this.layoutOptions(layoutName),
        });
        this.cy.add(this.addedElements(graph));
        this.fit();
        // Cytoscape caches where its container is; anything that moves or
        // resizes it (fonts loading, the page reflowing) misplaces clicks.
        if (typeof ResizeObserver !== 'undefined') {
            var cy = this.cy;
            new ResizeObserver(function () { cy.resize(); }).observe(this.stage);
        }
        this.paint();
        this.cy.on('tap', 'node', function (ev) { self.tapNode(ev.target); });
        this.cy.on('tap', 'edge', function (ev) {
            self.select({kind: 'edge', id: ev.target.data('ekey'), added: !!ev.target.data('added')});
        });
        this.cy.on('tap', function (ev) { if (ev.target === self.cy) { self.select(null); } });
    };

    GraphAnnotation.prototype.addedById = function (id) {
        var found = null;
        this.answer.added_edges.forEach(function (e) { if (e.id === id) { found = e; } });
        return found;
    };

    GraphAnnotation.prototype.paint = function () {
        if (!this.cy) { return; }
        var self = this;
        this.cy.nodes().forEach(function (n) {
            var label = self.answer.nodes[n.data('nid')];
            if (label) { n.data('labelColor', self.nodeColor[label] || '#4e79a7'); } else { n.removeData('labelColor'); }
        });
        this.cy.edges().forEach(function (e) {
            var key = e.data('ekey');
            var label;
            if (e.data('added')) {
                var a = self.addedById(key);
                label = a ? a.label : '';
            } else {
                label = self.answer.edges[key] ? self.answer.edges[key].label : '';
            }
            if (label) {
                e.data('labelColor', self.edgeColor[label] || '#4e79a7');
            } else if (e.data('added')) {
                e.data('labelColor', '#6d28d9');
            } else {
                e.removeData('labelColor');
            }
        });
    };

    GraphAnnotation.prototype.setMode = function (mode) {
        this.mode = mode;
        this.pendingSource = null;
        if (this.cy) { this.cy.nodes().removeClass('gr-source'); }
        var btn = this.root.querySelector('[data-gr-action="add_edge"]');
        if (btn) { btn.setAttribute('aria-pressed', mode === 'add' ? 'true' : 'false'); }
        this.stage.classList.toggle('gr-adding', mode === 'add');
        this.say(mode === 'add' ? (this.t.pick_source || 'Click the source node.') : (this.t.select_prompt || ''));
    };

    GraphAnnotation.prototype.tapNode = function (node) {
        var id = node.data('nid');
        if (this.mode !== 'add') {
            this.select({kind: 'node', id: id});
            return;
        }
        if (this.pendingSource === null) {
            this.pendingSource = id;
            node.addClass('gr-source');
            this.say(this.t.pick_target || 'Click the target node.');
            return;
        }
        var source = this.pendingSource;
        this.cy.nodes().removeClass('gr-source');
        this.pendingSource = null;
        // The same node twice is a self-loop, which item graphs can have too.
        this.addEdge(source, id);
    };

    /* One edge per "Add edge": the mode ends when it is added, so the next
       click selects as usual. */
    GraphAnnotation.prototype.addEdge = function (source, target, label) {
        var edge = {id: 'added-' + this.answer.next_added, source: source, target: target};
        this.answer.next_added += 1;
        if (this.hasEdgeLabels) { edge.label = label || ''; }
        this.answer.added_edges.push(edge);
        if (this.cy) {
            this.cy.add({group: 'edges', data: {id: 'a:' + edge.id, ekey: edge.id, added: true,
                                                source: 'n:' + source, target: 'n:' + target, caption: ''}});
        }
        if (this.mode === 'add') { this.setMode('label'); }
        this.paint();
        this.write();
        this.renderList();
        this.select({kind: 'edge', id: edge.id, added: true});
        this.say((this.t.edge_added || 'Edge added') + ': ' + this.nodeCaption(source) + ' → '
                 + this.nodeCaption(target));
        return edge;
    };

    GraphAnnotation.prototype.deleteAdded = function (id) {
        var before = this.answer.added_edges.length;
        this.answer.added_edges = this.answer.added_edges.filter(function (e) { return e.id !== id; });
        if (this.answer.added_edges.length === before) { return; }
        if (this.cy) { this.cy.remove(this.cy.getElementById('a:' + id)); }
        if (this.selected && this.selected.added && this.selected.id === id) { this.select(null); }
        this.write();
        this.renderList();
    };

    GraphAnnotation.prototype.deleteSelectedEdge = function () {
        var sel = this.selected;
        if (sel && sel.kind === 'edge' && sel.added) { this.deleteAdded(sel.id); }
    };

    GraphAnnotation.prototype.elementFor = function (sel) {
        if (!this.cy || !sel) { return null; }
        var prefix = sel.kind === 'node' ? 'n:' : (sel.added ? 'a:' : 'e:');
        var el = this.cy.getElementById(prefix + sel.id);
        return el && el.length ? el : null;
    };

    /* The selected element's attributes from the item, as a table. */
    GraphAnnotation.prototype.renderDetails = function () {
        var box = this.root.querySelector('.gr-details');
        if (!box) { return; }
        box.textContent = '';
        var sel = this.selected, attrs = [];
        if (sel && this.graph) {
            if (sel.kind === 'node') {
                this.graph.nodes.forEach(function (n) { if (n.id === sel.id) { attrs = [['id', n.id]].concat(n.attrs || []); } });
            } else if (!sel.added) {
                this.graph.edges.forEach(function (e) {
                    if (e.key === sel.id) { attrs = [['source', e.source], ['target', e.target]].concat(e.attrs || []); }
                });
            }
        }
        box.hidden = !attrs.length;
        if (!attrs.length) { return; }
        var h = document.createElement('p');
        h.className = 'gr-details-title';
        h.textContent = this.t.details || 'Details';
        box.appendChild(h);
        var dl = document.createElement('dl');
        attrs.forEach(function (kv) {
            var dt = document.createElement('dt');
            dt.textContent = kv[0];
            var dd = document.createElement('dd');
            dd.textContent = kv[1];
            dl.appendChild(dt);
            dl.appendChild(dd);
        });
        box.appendChild(dl);
    };

    /* Find a node by caption or id; select it and bring it into view. */
    GraphAnnotation.prototype.find = function (text) {
        var q = String(text || '').trim().toLowerCase();
        if (!q || !this.graph) { return; }
        var hit = null;
        this.graph.nodes.forEach(function (n) {
            if (hit) { return; }
            if (n.id.toLowerCase() === q || n.caption.toLowerCase() === q) { hit = n; }
        });
        if (!hit) {
            this.graph.nodes.forEach(function (n) {
                if (!hit && (n.caption.toLowerCase().indexOf(q) >= 0 || n.id.toLowerCase().indexOf(q) >= 0)) { hit = n; }
            });
        }
        if (!hit) { this.say((this.t.not_found || 'No node matches') + ': ' + text); return; }
        this.select({kind: 'node', id: hit.id});
        if (this.cy) {
            var el = this.cy.getElementById('n:' + hit.id);
            if (el && el.length) { this.cy.animate({center: {eles: el}, duration: 0}); }
        }
    };

    GraphAnnotation.prototype.select = function (sel) {
        this.selected = sel;
        if (this.cy) {
            this.cy.elements().unselect();
            var el = this.elementFor(sel);
            if (el) { el.select(); }
        }
        var del = this.root.querySelector('[data-gr-action="delete_edge"]');
        if (del) { del.disabled = !(sel && sel.kind === 'edge' && sel.added); }
        this.renderPalette();
        this.renderDetails();
        if (sel) {
            var what = sel.kind === 'node' ? (this.t.node || 'Node') : (this.t.edge || 'Edge');
            this.say(what + ' ' + this.describe(sel));
        } else if (this.mode !== 'add') {
            this.say(this.problemText || this.t.select_prompt || '');
        }
    };

    GraphAnnotation.prototype.nodeCaption = function (id) {
        var found = null;
        (this.graph ? this.graph.nodes : []).forEach(function (n) { if (n.id === id) { found = n; } });
        return found ? found.caption : id;
    };

    GraphAnnotation.prototype.describe = function (sel) {
        if (sel.kind === 'node') { return this.nodeCaption(sel.id); }
        var self = this;
        if (sel.added) {
            var a = this.addedById(sel.id);
            return a ? this.nodeCaption(a.source) + ' → ' + this.nodeCaption(a.target)
                       + ' (' + (this.t.added || 'added') + ')' : sel.id;
        }
        var e = null;
        (this.graph ? this.graph.edges : []).forEach(function (x) { if (x.key === sel.id) { e = x; } });
        if (!e) { return sel.id; }
        var text = self.nodeCaption(e.source) + ' → ' + self.nodeCaption(e.target);
        if (e.caption) { text += ' (' + e.caption + ')'; }
        // Parallel edges with the same caption would read the same.
        if (this.ambiguous && this.ambiguous[text]) { text += ' [' + e.key + ']'; }
        return text;
    };

    GraphAnnotation.prototype.renderPalette = function () {
        var p = this.palette;
        if (!p) { return; }
        p.textContent = '';
        var sel = this.selected;
        var labels = sel ? (sel.kind === 'node' ? this.cfg.nodeLabels : this.cfg.edgeLabels) || [] : [];
        // The row stays, empty, when there is nothing to label: showing and
        // hiding it moved the drawing, and Cytoscape's clicks with it.
        if (!sel || !labels.length) { return; }
        var current = this.labelOf(sel);
        var heading = document.createElement('span');
        heading.className = 'gr-palette-title';
        heading.textContent = sel.kind === 'node' ? (this.t.node_labels || 'Node label') : (this.t.edge_labels || 'Edge label');
        p.appendChild(heading);
        labels.forEach(function (l) {
            var b = document.createElement('button');
            b.type = 'button';
            b.className = 'gr-btn gr-label-btn';
            b.setAttribute('data-gr-label', l.name);
            b.setAttribute('aria-pressed', current === l.name ? 'true' : 'false');
            var sw = document.createElement('span');
            sw.className = 'gr-swatch';
            sw.style.background = l.color;
            sw.setAttribute('aria-hidden', 'true');
            b.appendChild(sw);
            b.appendChild(document.createTextNode(l.name));
            p.appendChild(b);
        });
        var clear = document.createElement('button');
        clear.type = 'button';
        clear.className = 'gr-btn';
        clear.setAttribute('data-gr-label', '');
        clear.textContent = this.t.clear_label || 'Clear label';
        p.appendChild(clear);
    };

    GraphAnnotation.prototype.labelOf = function (sel) {
        if (sel.kind === 'node') { return this.answer.nodes[sel.id] || ''; }
        if (sel.added) {
            var a = this.addedById(sel.id);
            return a ? (a.label || '') : '';
        }
        return this.answer.edges[sel.id] ? this.answer.edges[sel.id].label : '';
    };

    GraphAnnotation.prototype.setLabel = function (sel, label) {
        if (sel.kind === 'node') {
            if (label) { this.answer.nodes[sel.id] = label; } else { delete this.answer.nodes[sel.id]; }
        } else if (sel.added) {
            var a = this.addedById(sel.id);
            if (a && this.hasEdgeLabels) { a.label = label; }
        } else if (label) {
            this.answer.edges[sel.id] = {label: label};
        } else {
            delete this.answer.edges[sel.id];
        }
        this.paint();
        this.write();
    };

    GraphAnnotation.prototype.applyLabel = function (label) {
        if (!this.selected) { return; }
        this.setLabel(this.selected, label);
        this.renderPalette();
        this.refreshList();
        this.say((label || (this.t.unlabeled || 'No label')) + ': ' + this.describe(this.selected));
    };

    function option(value, text) {
        var o = document.createElement('option');
        o.value = value;
        o.textContent = text;
        return o;
    }

    /* The list view: one menu per node and per edge, a Delete button per
       added edge, and a row of menus to add one. */
    GraphAnnotation.prototype.renderList = function () {
        var self = this;
        var body = this.listBody;
        if (!body || !this.graph) { return; }
        body.textContent = '';
        this.rowSelects = [];
        // Edge descriptions that would read the same get their key appended.
        var seen = Object.create(null);
        this.ambiguous = Object.create(null);
        this.graph.edges.forEach(function (e) {
            var text = self.nodeCaption(e.source) + ' → ' + self.nodeCaption(e.target) + (e.caption ? ' (' + e.caption + ')' : '');
            if (seen[text]) { self.ambiguous[text] = true; }
            seen[text] = true;
        });
        // First, so it is not below thousands of rows on a big graph.
        if (this.cfg.allowAddEdges) { this.renderAddRow(body); }
        var sections = [];
        if ((this.cfg.nodeLabels || []).length) {
            sections.push({kind: 'node', title: this.t.nodes || 'Nodes', labels: this.cfg.nodeLabels,
                           rows: this.graph.nodes.map(function (n) { return {kind: 'node', id: n.id}; })});
        }
        var edgeRows = [];
        if (this.hasEdgeLabels) {
            edgeRows = this.graph.edges.map(function (e) { return {kind: 'edge', id: e.key, added: false}; });
        }
        this.answer.added_edges.forEach(function (e) { edgeRows.push({kind: 'edge', id: e.id, added: true}); });
        if (edgeRows.length) {
            sections.push({kind: 'edge', title: this.t.edges || 'Edges', labels: this.cfg.edgeLabels || [], rows: edgeRows});
        }
        sections.forEach(function (sec) {
            var h = document.createElement('h4');
            h.className = 'gr-list-title';
            h.textContent = sec.title;
            body.appendChild(h);
            var table = document.createElement('table');
            table.className = 'gr-table';
            sec.rows.forEach(function (row) {
                var tr = document.createElement('tr');
                var th = document.createElement('th');
                th.scope = 'row';
                var text = self.describe(row);
                th.textContent = text;
                var td = document.createElement('td');
                var what = sec.kind === 'node' ? (self.t.node || 'Node') : (self.t.edge || 'Edge');
                if (sec.labels.length) {
                    var sel = document.createElement('select');
                    sel.className = 'gr-select';
                    sel.setAttribute('aria-label', what + ' ' + text);
                    sel.appendChild(option('', self.t.unlabeled || 'No label'));
                    sec.labels.forEach(function (l) { sel.appendChild(option(l.name, l.name)); });
                    sel.value = self.labelOf(row);
                    sel.addEventListener('change', function () {
                        self.setLabel(row, sel.value);
                        var s = self.selected;
                        if (s && s.kind === row.kind && s.id === row.id && !!s.added === !!row.added) { self.renderPalette(); }
                    });
                    sel.addEventListener('focus', function () { self.highlight(row); });
                    self.rowSelects.push({row: row, select: sel});
                    td.appendChild(sel);
                }
                if (row.added) {
                    var del = document.createElement('button');
                    del.type = 'button';
                    del.className = 'gr-btn gr-row-delete';
                    del.textContent = self.t.delete_edge || 'Delete added edge';
                    del.setAttribute('aria-label', (self.t.delete_edge || 'Delete added edge') + ': ' + text);
                    del.addEventListener('click', function () { self.deleteAdded(row.id); });
                    td.appendChild(del);
                }
                tr.appendChild(th);
                tr.appendChild(td);
                table.appendChild(tr);
            });
            body.appendChild(table);
        });
    };

    GraphAnnotation.prototype.renderAddRow = function (body) {
        var self = this;
        var h = document.createElement('h4');
        h.className = 'gr-list-title';
        h.textContent = this.t.add_row || 'Add an edge';
        body.appendChild(h);
        var row = document.createElement('div');
        row.className = 'gr-add-row';
        function nodeSelect(name) {
            var lab = document.createElement('label');
            lab.className = 'gr-add-field';
            lab.appendChild(document.createTextNode(name + ' '));
            var s = document.createElement('select');
            s.className = 'gr-select';
            self.graph.nodes.forEach(function (n) { s.appendChild(option(n.id, n.caption)); });
            lab.appendChild(s);
            row.appendChild(lab);
            return s;
        }
        var from = nodeSelect(this.t.from || 'From');
        var to = nodeSelect(this.t.to || 'To');
        if (this.graph.nodes.length > 1) { to.selectedIndex = 1; }
        var labelSel = null;
        if (this.hasEdgeLabels) {
            var lab = document.createElement('label');
            lab.className = 'gr-add-field';
            lab.appendChild(document.createTextNode((this.t.edge_labels || 'Edge label:') + ' '));
            labelSel = document.createElement('select');
            labelSel.className = 'gr-select';
            labelSel.appendChild(option('', this.t.unlabeled || 'No label'));
            this.cfg.edgeLabels.forEach(function (l) { labelSel.appendChild(option(l.name, l.name)); });
            lab.appendChild(labelSel);
            row.appendChild(lab);
        }
        var add = document.createElement('button');
        add.type = 'button';
        add.className = 'gr-btn gr-add-btn';
        add.textContent = this.t.add_edge || 'Add edge';
        add.addEventListener('click', function () {
            self.addEdge(from.value, to.value, labelSel ? labelSel.value : '');
            var again = self.listBody.querySelector('.gr-add-btn');
            if (again) { again.focus(); }
        });
        row.appendChild(add);
        body.appendChild(row);
    };

    GraphAnnotation.prototype.refreshList = function () {
        var self = this;
        (this.rowSelects || []).forEach(function (r) { r.select.value = self.labelOf(r.row); });
    };

    /* Show in the drawing the element a list row is about, without moving
       focus out of the list. */
    GraphAnnotation.prototype.highlight = function (sel) {
        if (!this.cy) { return; }
        this.cy.elements().unselect();
        var el = this.elementFor(sel);
        if (el) { el.select(); }
    };

    function boot() {
        document.querySelectorAll('.graph-annotation-container').forEach(function (root) {
            if (root._grAnnotation) { return; }
            try {
                root._grAnnotation = new GraphAnnotation(root);
                root._grAnnotation.init();
            } catch (e) {
                console.error('[graph_annotation] failed to start', e);
            }
        });
    }

    window.PotatoGraphAnnotation = {GraphAnnotation: GraphAnnotation, parseGraph: parseGraph, boot: boot};
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = {GraphAnnotation: GraphAnnotation, parseGraph: parseGraph};
    }
    if (typeof document !== 'undefined') {
        if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', boot); }
        else { boot(); }
    }
})();
