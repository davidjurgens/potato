/*
 * phylo_tree: label the branches of a phylogenetic tree.
 *
 * The answer is one JSON value in the container's .annotation-data-input:
 *   {branches: {key: label}, tagged_newick: "...{label}..."}
 * A tip's branch is keyed by the tip's name, with "#k" added when the name
 * occurs more than once (the k-th such tip in the tree, from the top). A
 * clade's branch is keyed by its tips' keys, sorted, in braces: "{A,B}".
 * Internal node names are not used, since they are often support values.
 * tagged_newick is written here from the same labels, so the two agree.
 * When the tree cannot be drawn, the answer is {branches: {}, unreadable:
 * "<why>"}, which lets a required item be passed.
 *
 * phylotree.js (static/vendor/phylotree-2.7.0, MIT, d3 bundled) draws the
 * tree and keeps the labels as its "selection sets"; it needs underscore
 * (static/vendor/underscore-1.13.9) as a global. Both load once, in order,
 * when the first tree boots. Clicking a branch or a tip name gives it the
 * active label, or takes the label off if it already has it. The list under
 * the drawing sets the same labels with menus, for keyboard and screen
 * reader users.
 */
(function () {
    'use strict';

    var LIBS = ['/static/vendor/underscore-1.13.9/underscore-umd-min.js',
                '/static/vendor/phylotree-2.7.0/phylotree.min.js'];
    var loading = null;
    var RADIAL_MIN_WIDTH = 480;

    function loadScript(src) {
        return new Promise(function (resolve, reject) {
            var s = document.createElement('script');
            s.src = src;
            s.onload = resolve;
            s.onerror = function () { reject(new Error('Could not load ' + src)); };
            document.head.appendChild(s);
        });
    }

    function loadPhylotree() {
        if (window.phylotree && window.phylotree.phylotree) { return Promise.resolve(window.phylotree); }
        if (loading) { return loading; }
        loading = (window._ ? Promise.resolve() : loadScript(LIBS[0]))
            .then(function () { return loadScript(LIBS[1]); })
            .then(function () {
                if (!window.phylotree || !window.phylotree.phylotree) { throw new Error('phylotree did not load'); }
                return window.phylotree;
            })
            .catch(function (e) { loading = null; throw e; });
        return loading;
    }

    function fetchItem() {
        var url = window.potatoUrl ? window.potatoUrl('/api/instance_data') : '/api/instance_data';
        return fetch(url, {credentials: 'same-origin'}).then(function (r) {
            if (!r.ok) { throw new Error('instance data ' + r.status); }
            return r.json();
        });
    }

    function isTip(n) { return !n.children || !n.children.length; }

    function tipNames(node) {
        var out = [];
        (function walk(n) {
            if (isTip(n)) { out.push(n.data.name || ''); return; }
            n.children.forEach(walk);
        })(node);
        return out.sort();
    }

    /* Newick with its [...] comments taken out (NHX and the like): phylotree
       reads "C[&&NHX:S=x]" as a tip named "C[&&NHX". Quoted names keep
       their brackets. */
    function stripComments(text) {
        var out = '', quote = false, depth = 0;
        for (var i = 0; i < text.length; i++) {
            var c = text[i];
            if (quote) {
                out += c;
                if (c === "'") { quote = false; }
            } else if (depth) {
                if (c === '[') { depth += 1; } else if (c === ']') { depth -= 1; }
            } else if (c === '[') {
                depth = 1;
            } else {
                if (c === "'") { quote = true; }
                out += c;
            }
        }
        return {text: out, changed: out !== text};
    }

    /* {node -> key} for every node but the root, which has no branch. Tips
       by name (name#k for a repeated name); clades by their tips' keys. */
    function nodeKeys(tree) {
        var all = [];
        tree.traverse_and_compute(function (n) { all.push(n); }, 'pre-order');
        // Prototype-free: a tip named "constructor" is a name like any other.
        var count = Object.create(null), seen = Object.create(null), tipKey = new Map();
        all.forEach(function (n) {
            if (isTip(n)) { var nm = n.data.name || ''; count[nm] = (count[nm] || 0) + 1; }
        });
        all.forEach(function (n) {
            if (!isTip(n)) { return; }
            var nm = n.data.name || '';
            seen[nm] = (seen[nm] || 0) + 1;
            tipKey.set(n, count[nm] === 1 ? nm : nm + '#' + seen[nm]);
        });
        var keys = new Map();
        all.forEach(function (n) {
            if (!n.parent) { return; }
            if (isTip(n)) { keys.set(n, tipKey.get(n)); return; }
            var tips = [];
            (function walk(m) { if (isTip(m)) { tips.push(tipKey.get(m)); } else { m.children.forEach(walk); } })(n);
            keys.set(n, '{' + tips.sort().join(',') + '}');
        });
        return keys;
    }

    function quoteName(name) {
        if (!name) { return ''; }
        return /[\s()\[\]':;,{}]/.test(name) ? "'" + name.replace(/'/g, "''") + "'" : name;
    }

    /* The root's name as the input wrote it ("" when it has none; phylotree
       names an unnamed root "root"). */
    function rootName(newick) {
        var m = /\)\s*('(?:[^']|'')*'|[^():;,\[\]{}\s]*)\s*(?:\{[^}]*\})?\s*(?::[^;()]*)?\s*;?\s*$/.exec(newick);
        if (!m || !m[1]) { return ''; }
        return m[1].charAt(0) === "'" ? m[1].slice(1, -1).replace(/''/g, "'") : m[1];
    }

    /* The tree as Newick, with "{label}" after each labelled node's name.
       Lengths are written as the input gave them; the root keeps the name
       the input gave it (rootLabel) and gets no length it did not have. */
    function writeNewick(root, labelOf, rootLabel) {
        function w(n) {
            var s = '';
            if (!isTip(n)) { s += '(' + n.children.map(w).join(',') + ')'; }
            s += quoteName(n.parent ? (n.data.name || '') : (rootLabel || ''));
            var label = n.parent ? labelOf(n) : '';
            if (label) { s += '{' + label + '}'; }
            var len = n.data.attribute;
            if (len !== undefined && len !== null && String(len) !== '') { s += ':' + len; }
            return s;
        }
        return w(root) + ';';
    }

    function PhyloTree(root) {
        this.root = root;
        this.cfg = {};
        try { this.cfg = JSON.parse(root.getAttribute('data-pt-config') || '{}'); } catch (e) { this.cfg = {}; }
        this.t = this.cfg.texts || {};
        this.labels = this.cfg.labels || [];
        this.input = root.querySelector('.annotation-data-input');
        this.stage = root.querySelector('.pt-stage');
        this.palette = root.querySelector('.pt-palette');
        this.status = root.querySelector('.pt-status');
        this.listBody = root.querySelector('.pt-list-body');
        this.stored = Object.create(null);
        this.hasStored = false;
        this.active = this.labels.length ? this.labels[0].name : null;
        this.restoring = false;
        this.labelNames = Object.create(null);
        this.labels.forEach(function (l) { this.labelNames[l.name] = true; }, this);
    }

    /* Only an answer the server set or this page wrote: browsers restore
       hidden inputs across reloads. */
    PhyloTree.prototype.readStored = function () {
        var h = this.input;
        if (!h || !h.value) { return; }
        if (h.getAttribute('data-server-set') !== 'true' && h.getAttribute('data-modified') !== 'true') { return; }
        try {
            var a = JSON.parse(h.value);
            this.storedUnreadable = !!(a && a.unreadable);
            var b = a && a.branches;
            if (b && typeof b === 'object' && !Array.isArray(b)) {
                var self = this;
                Object.keys(b).forEach(function (k) { if (typeof b[k] === 'string') { self.stored[k] = b[k]; } });
                this.hasStored = Object.keys(this.stored).length > 0;
            }
        } catch (e) { console.error('[phylo_tree] stored answer unreadable', e); }
    };

    PhyloTree.prototype.say = function (text) { if (this.status) { this.status.textContent = text; } };

    PhyloTree.prototype.init = function () {
        var self = this;
        this.readStored();
        this.renderPalette();
        if (this.active) { this.say((this.t.select_prompt || '') + ' ' + this.active); }
        var filter = this.root.querySelector('.pt-filter');
        if (filter) { filter.addEventListener('input', function () { self.applyFilter(); }); }
        this.root.addEventListener('click', function (e) {
            var b = e.target.closest && e.target.closest('[data-pt-label]');
            if (!b || !self.root.contains(b)) { return; }
            self.setActive(b.getAttribute('data-pt-label'));
        });
        Promise.all([loadPhylotree(), fetchItem()]).then(function (res) {
            var raw = (res[1] || {})[self.cfg.treeField || 'tree'];
            self.draw(res[0], typeof raw === 'string' ? raw.trim() : '');
        }).catch(function (err) {
            console.error('[phylo_tree]', err);
            self.stage.textContent = (self.t.no_tree || 'This item has no tree.') + ' (' + err.message + ')';
        });
    };

    /* The tree cannot be shown: say why, and (unless labels are already
       stored) record why as the answer, so a required item can be passed. */
    PhyloTree.prototype.noTree = function (why) {
        var text = {no_tree: this.t.no_tree, unreadable: this.t.unreadable, too_small: this.t.too_small}[why]
            || this.t.no_tree || 'This item has no tree to show.';
        this.stage.textContent = '';
        var p = document.createElement('p');
        p.className = 'pt-loading';
        p.textContent = text;
        this.stage.appendChild(p);
        this.say(text);
        if (this.palette) { this.palette.hidden = true; }
        var list = this.root.querySelector('.pt-list');
        if (list) { list.hidden = true; }
        if (!this.hasStored && this.input) {
            this.input.value = JSON.stringify({branches: {}, tagged_newick: '', unreadable: why});
            this.input.setAttribute('data-modified', 'true');
            this.input.dispatchEvent(new Event('change', {bubbles: true}));
        }
    };

    PhyloTree.prototype.draw = function (lib, newick) {
        var self = this;
        if (!newick) { this.noTree('no_tree'); return; }
        newick = stripComments(newick).text;
        this.rootLabel = rootName(newick);
        var tree;
        try { tree = new lib.phylotree(newick); } catch (e) { tree = null; }
        var tips = 0;
        try { tips = tree && tree.nodes ? tree.getTips().length : 0; } catch (e) { tips = 0; }
        if (!tree || !tree.nodes || (tree.parsed_tags === undefined && !tips)) { this.noTree('unreadable'); return; }
        if (tips < 2) { this.noTree(tips ? 'too_small' : 'unreadable'); return; }
        this.tree = tree;
        this.keys = nodeKeys(tree);
        this.byKey = Object.create(null);
        this.keys.forEach(function (k, n) { self.byKey[k] = n; });
        this.stage.textContent = '';
        if (!this.cfg.branchLengths) {
            // Cladogram: every branch the same length.
            tree.setBranchLength(function () { return 1; });
        }
        var width = Math.max(240, this.stage.clientWidth - 16);
        var radial = !!this.cfg.radial && width >= RADIAL_MIN_WIDTH;
        if (this.cfg.autoHeight) {
            // About 18 px per tip, so names do not overlap on a big tree; the
            // stage scrolls. A radial tree is as tall as it is wide.
            var want = radial ? Math.min(width, 900) : Math.max(this.cfg.height || 460, tips * 18 + 60);
            this.stage.style.height = want + 'px';
        }
        var height = Math.max(160, this.stage.clientHeight - 16);
        var sets = this.labels.map(function (l) { return {name: l.name, color: l.color}; });
        this.r = tree.render({
            container: this.stage,
            width: width,
            height: height,
            'left-right-spacing': 'fit-to-size',
            'top-bottom-spacing': 'fit-to-size',
            // A radial tree on a phone-width stage shrinks to a dot at the
            // centre, with only the tip names visible; draw it linear there.
            'is-radial': radial,
            'align-tips': !!this.cfg.alignTips,
            // A radial tree has no straight axis for a scale bar to measure.
            'show-scale': !radial && !!this.cfg.branchLengths && tree.hasBranchLengths(),
            'selection-mode': 'multi-set',
            'selection-sets': sets,
            'show-menu': false,
            collapsible: false,
            selectable: false,
            brush: false,
            transitions: false,
        });
        var svg = this.r.show();
        this.stage.appendChild(svg);
        if (this.active) { this.r.setActiveSet(this.active); }
        // Restore without writing: the stored answer is already the answer.
        // On a first visit, labels the tree already carries ({Foreground},
        // as HyPhy files do) are taken as a starting answer, and saved.
        this.restoring = true;
        var seeded = false;
        if (this.hasStored) {
            Object.keys(this.stored).forEach(function (k) {
                var n = self.byKey[k];
                if (n && self.labelNames[self.stored[k]]) { self.r.addToSet(n, self.stored[k]); }
            });
        } else {
            this.keys.forEach(function (k, n) {
                var tag = n.data.annotation;
                if (tag && self.labelNames[tag]) { self.r.addToSet(n, tag); seeded = true; }
            });
        }
        this.r.update();
        this.restoring = false;
        // The tree draws now, though an earlier visit could not: the item's
        // data was fixed. Its "unreadable" marker would pass it unanswered.
        if (this.storedUnreadable && !seeded && !this.hasStored) { this.sync(); }
        // After update(): before it, the radial drawing has no size yet.
        if (radial) { this.fitRadial(svg); }
        if (seeded) { this.sync(); }
        this.r.on('setChange', function () { if (!self.restoring) { self.sync(); } });
        this.r.on('branchClick', function (link) {
            if (link && link.target) { self.announce(link.target); }
        });
        // phylotree tags a branch when its line is clicked; a tip's name is
        // the bigger target, so it does the same.
        this.r.on('nodeClick', function (node) {
            if (!node || !node.parent || !self.active) { return; }
            if (self.r.getNodeSet(node) === self.active) {
                self.r.removeFromSet(node, self.active);
            } else {
                self.r.addToSet(node, self.active);
            }
            self.r.update();
            self.announce(node);
        });
        this.renderList();
    };

    /* phylotree draws a radial tree a few hundred pixels across whatever
       the stage; scale the drawing to the stage with the viewBox (clicks
       follow, since SVG maps them through it). */
    PhyloTree.prototype.fitRadial = function (svg) {
        var g = svg.querySelector('.phylotree-container');
        if (!g) { return; }
        // Measured in the SVG's own pixels (no viewBox yet): getBBox() would
        // leave out the container's translate.
        var s = svg.getBoundingClientRect(), r = g.getBoundingClientRect();
        if (!r.width || !r.height || !s.width) { return; }
        var x = r.left - s.left, y = r.top - s.top;
        var stageW = Math.max(240, this.stage.clientWidth - 16);
        var stageH = Math.max(160, this.stage.clientHeight - 16);
        var pad = 16;
        // Enlarge at most twice: past that, names grow huge on a small tree.
        var scale = Math.min(stageW / (r.width + 2 * pad), stageH / (r.height + 2 * pad), 2);
        var w = stageW / scale, h = stageH / scale;
        var cx = x + r.width / 2, cy = y + r.height / 2;
        svg.setAttribute('viewBox', [cx - w / 2, cy - h / 2, w, h].join(' '));
        svg.setAttribute('preserveAspectRatio', 'xMidYMid meet');
        svg.setAttribute('width', stageW);
        svg.setAttribute('height', stageH);
    };

    PhyloTree.prototype.describe = function (node) {
        if (!node.children || !node.children.length) { return node.data.name || '?'; }
        var tips = tipNames(node);
        var shown = tips.length > 4 ? tips.slice(0, 3).join(', ') + ', … (' + tips.length + ')' : tips.join(', ');
        return (node.data.name ? node.data.name + ': ' : '') + shown;
    };

    PhyloTree.prototype.announce = function (node) {
        var label = this.r.getNodeSet(node);
        this.say((label ? (this.t.labelled || 'Labelled') + ' ' + label : (this.t.unlabelled || 'No label'))
                 + ': ' + this.describe(node));
    };

    PhyloTree.prototype.sync = function () {
        var self = this;
        var branches = Object.create(null);
        this.labels.forEach(function (l) {
            self.r.getSetMembers(l.name).forEach(function (n) {
                var k = self.keys.get(n);
                if (k) { branches[k] = l.name; }
            });
        });
        var tagged = '';
        try {
            tagged = writeNewick(this.tree.getRootNode(), function (n) { return self.r.getNodeSet(n) || ''; },
                                 this.rootLabel);
        } catch (e) { tagged = ''; }
        var h = this.input;
        if (h) {
            h.value = JSON.stringify({branches: branches, tagged_newick: tagged});
            h.setAttribute('data-modified', 'true');
            h.dispatchEvent(new Event('change', {bubbles: true}));
            h.dispatchEvent(new Event('input', {bubbles: true}));
        }
        this.refreshList();
    };

    PhyloTree.prototype.setActive = function (name) {
        this.active = name;
        if (this.r) { this.r.setActiveSet(name); }
        this.renderPalette();
        this.say((this.t.select_prompt || '') + ' ' + name);
    };

    PhyloTree.prototype.renderPalette = function () {
        var p = this.palette;
        if (!p) { return; }
        p.textContent = '';
        var self = this;
        this.labels.forEach(function (l) {
            var b = document.createElement('button');
            b.type = 'button';
            b.className = 'pt-btn';
            b.setAttribute('data-pt-label', l.name);
            b.setAttribute('aria-pressed', l.name === self.active ? 'true' : 'false');
            var sw = document.createElement('span');
            sw.className = 'pt-swatch';
            sw.style.background = l.color;
            sw.setAttribute('aria-hidden', 'true');
            b.appendChild(sw);
            b.appendChild(document.createTextNode(l.name));
            p.appendChild(b);
        });
    };

    /* One menu per tip, then per clade, in tree order. */
    PhyloTree.prototype.renderList = function () {
        var self = this;
        var body = this.listBody;
        if (!body || !this.tree) { return; }
        body.textContent = '';
        var tips = [], clades = [];
        this.keys.forEach(function (k, n) { ((n.children && n.children.length) ? clades : tips).push(n); });
        this.selects = [];
        [[this.t.tips || 'Tips', this.t.tip || 'Tip', tips], [this.t.clades || 'Clades', this.t.clade || 'Clade', clades]]
            .forEach(function (sec) {
                if (!sec[2].length) { return; }
                var h = document.createElement('h4');
                h.className = 'pt-list-title';
                h.textContent = sec[0];
                body.appendChild(h);
                var table = document.createElement('table');
                table.className = 'pt-table';
                sec[2].forEach(function (n) {
                    var tr = document.createElement('tr');
                    var th = document.createElement('th');
                    th.scope = 'row';
                    th.textContent = self.describe(n);
                    var td = document.createElement('td');
                    var sel = document.createElement('select');
                    sel.className = 'pt-select';
                    sel.setAttribute('aria-label', sec[1] + ' ' + self.describe(n));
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
                    sel.value = self.r.getNodeSet(n) || '';
                    sel.addEventListener('change', function () {
                        var cur = self.r.getNodeSet(n);
                        if (sel.value) { self.r.addToSet(n, sel.value); }
                        else if (cur) { self.r.removeFromSet(n, cur); }
                        self.r.update();
                    });
                    self.selects.push({node: n, select: sel});
                    td.appendChild(sel);
                    tr.appendChild(th);
                    tr.appendChild(td);
                    table.appendChild(tr);
                });
                body.appendChild(table);
            });
    };

    /* Rows whose tip or clade text contains the filter text. */
    PhyloTree.prototype.applyFilter = function () {
        var f = this.root.querySelector('.pt-filter');
        var q = f ? f.value.trim().toLowerCase() : '';
        (this.selects || []).forEach(function (s) {
            var tr = s.select.closest('tr');
            // The row's name only: the menu's options ("Foreground", "No
            // label") would match almost any letter.
            var th = tr && tr.querySelector('th');
            if (tr) { tr.hidden = !!q && (th ? th.textContent : '').toLowerCase().indexOf(q) < 0; }
        });
    };

    PhyloTree.prototype.refreshList = function () {
        var self = this;
        (this.selects || []).forEach(function (s) { s.select.value = self.r.getNodeSet(s.node) || ''; });
    };

    function boot() {
        document.querySelectorAll('.phylo-tree-container').forEach(function (root) {
            if (root._ptTree) { return; }
            try {
                root._ptTree = new PhyloTree(root);
                root._ptTree.init();
            } catch (e) {
                console.error('[phylo_tree] failed to start', e);
            }
        });
    }

    window.PotatoPhyloTree = {PhyloTree: PhyloTree, nodeKeys: nodeKeys, boot: boot};
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = {PhyloTree: PhyloTree, nodeKeys: nodeKeys, tipNames: tipNames,
                          stripComments: stripComments, writeNewick: writeNewick, rootName: rootName};
    }
    if (typeof document !== 'undefined') {
        if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', boot); }
        else { boot(); }
    }
})();
