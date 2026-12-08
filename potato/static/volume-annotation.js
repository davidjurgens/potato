/*
 * volume_annotation: three linked slice views of a 3D medical volume, with
 * per-label brush masks, boxes and polygons.
 *
 * The server renders slices (potato/media/volumes.py); this file paints the
 * overlays and keeps the annotation. Voxel indices (i, j, k) are in the
 * volume's canonical RAS+ orientation and every view maps screen pixels to
 * them exactly as volumes.py documents:
 *
 *   axial    (k fixed): row r -> j = nJ-1-r, column c -> i = nI-1-c
 *   coronal  (j fixed): row r -> k = nK-1-r, column c -> i = nI-1-c
 *   sagittal (i fixed): row r -> k = nK-1-r, column c -> j = nJ-1-c
 *
 * Masks are kept per label as a map from axial slice k to a Uint8Array of
 * nJ*nI (row j, column i), and stored run-length encoded in the same layout
 * (see volume_masks.py). Painting on a coronal or sagittal view writes into
 * the axial slices it crosses.
 */
(function (root) {
    'use strict';

    // -- run-length encoding (mirrors potato/media/volume_masks.py) --------

    function rleEncode(arr) {
        const counts = [];
        let current = 0, run = 0;
        for (let n = 0; n < arr.length; n++) {
            const v = arr[n] ? 1 : 0;
            if (v === current) { run++; continue; }
            counts.push(run);
            current = v;
            run = 1;
        }
        counts.push(run);
        return counts;
    }

    function rleDecode(counts, size) {
        const out = new Uint8Array(size);
        let pos = 0, value = 0;
        for (const c of counts || []) {
            if (value) out.fill(1, pos, Math.min(size, pos + c));
            pos += c;
            value = 1 - value;
        }
        return out;
    }

    /** Whether stored counts mark any voxel (a run at an odd index). */
    function rleAny(counts) {
        if (!counts) return false;
        for (let n = 1; n < counts.length; n += 2) if (counts[n] > 0) return true;
        return false;
    }

    /**
     * Call ``cb(start, end)`` for each run of set voxels in ``counts``,
     * clipped to ``size``.
     */
    function rleRuns(counts, size, cb) {
        let pos = 0;
        for (let n = 0; n < counts.length && pos < size; n++) {
            const end = Math.min(size, pos + counts[n]);
            if (n % 2 && end > pos) cb(pos, end);
            pos = end;
        }
    }

    /**
     * One label's axial slices, kept as the run-length counts they are
     * stored in. A slice is expanded to a plane only while it is painted,
     * and folded back by ``compact()`` (each stroke, each save). A
     * whole-brain parcellation (110 labels on 256^3) is ~0.35 GB as planes
     * and a few MB as counts.
     *
     * Counts are never changed in place, so a copy (``clone()``, used by
     * undo) shares them: an undo step costs one Map entry per slice, not a
     * copy of every voxel.
     *
     * It reads like the ``Map(k -> plane)`` it replaced: ``get(k)`` returns
     * a plane (decoded, a copy, unless the slice is being painted),
     * ``keys()``, ``size`` and iteration yield ``[k, plane]``.
     */
    class LabelSlices {
        constructor(planeSize) {
            this.planeSize = planeSize;
            this.counts = new Map();      // k -> counts (read-only arrays)
            this.planes = new Map();      // k -> Uint8Array being painted
        }

        static fromStored(slices, planeSize) {
            const out = new LabelSlices(planeSize);
            for (const [k, counts] of Object.entries(slices || {})) {
                if (Array.isArray(counts) && rleAny(counts)) out.counts.set(Number(k), counts);
            }
            return out;
        }

        get size() { return this.counts.size + this.planes.size; }

        has(k) { return this.planes.has(k) || this.counts.has(k); }

        keys() { return [...this.counts.keys(), ...this.planes.keys()][Symbol.iterator](); }

        /** A plane for slice ``k`` (a decoded copy unless it is being painted). */
        get(k) {
            const plane = this.planes.get(k);
            if (plane) return plane;
            const counts = this.counts.get(k);
            return counts ? rleDecode(counts, this.planeSize) : undefined;
        }

        * [Symbol.iterator]() {
            for (const k of [...this.keys()]) yield [k, this.get(k)];
        }

        /** The plane to paint slice ``k`` into; null when it is empty and
         * ``create`` is false (erasing nothing). */
        plane(k, create) {
            let plane = this.planes.get(k);
            if (plane) return plane;
            const counts = this.counts.get(k);
            if (!counts && !create) return null;
            plane = counts ? rleDecode(counts, this.planeSize) : new Uint8Array(this.planeSize);
            this.counts.delete(k);
            this.planes.set(k, plane);
            return plane;
        }

        /** Fold painted planes back into counts; drop empty slices. */
        compact() {
            for (const [k, plane] of this.planes) {
                const counts = rleEncode(plane);
                if (counts.length > 1) this.counts.set(k, counts);
            }
            this.planes.clear();
            return this;
        }

        clone() {
            this.compact();
            const out = new LabelSlices(this.planeSize);
            out.counts = new Map(this.counts);
            return out;
        }

        any() {
            for (const counts of this.counts.values()) if (rleAny(counts)) return true;
            for (const plane of this.planes.values()) if (plane.some(v => v)) return true;
            return false;
        }

        /** Call ``cb(start, end)`` for each run of set voxels of slice ``k``. */
        runs(k, cb) {
            const plane = this.planes.get(k);
            if (plane) {
                let start = -1;
                for (let n = 0; n <= plane.length; n++) {
                    const on = n < plane.length && plane[n];
                    if (on && start < 0) start = n;
                    else if (!on && start >= 0) { cb(start, n); start = -1; }
                }
                return;
            }
            const counts = this.counts.get(k);
            if (counts) rleRuns(counts, this.planeSize, cb);
        }

        /** ``{k: counts}`` for the stored answer, slices in order. */
        toStored() {
            this.compact();
            const out = {};
            for (const k of [...this.counts.keys()].sort((a, b) => a - b)) {
                out[String(k)] = Array.from(this.counts.get(k));
            }
            return out;
        }
    }

    function hexToRgb(hex) {
        const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || ''));
        const n = m ? parseInt(m[1], 16) : 0xe6553a;
        return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
    }

    /** Ray casting: whether (x, y) is inside the polygon ``points``. */
    function polygonContains(points, x, y) {
        let inside = false;
        for (let a = 0, b = points.length - 1; a < points.length; b = a++) {
            const [xa, ya] = points[a], [xb, yb] = points[b];
            if ((ya > y) !== (yb > y) && x < (xb - xa) * (y - ya) / (yb - ya) + xa) {
                inside = !inside;
            }
        }
        return inside;
    }

    class VolumeAnnotationManager {
        constructor(container, inputId, config) {
            this.container = container;
            this.input = document.getElementById(inputId);
            this.config = config;
            this.labels = config.labels || [];
            this.label = this.labels.length ? this.labels[0].name : null;
            this.tool = 'navigate';
            this.masks = {};          // label -> LabelSlices (axial slice k -> counts)
            this.shapes = [];         // {label, axis, index, type, points: [[i,j,k]...]}
            this.nodes = [];          // skeleton: {id, label, position: [i,j,k], radius, parent}
            this.selectedNode = null; // the node the next skeleton node joins
            this.history = [];
            this.views = {};
            this.cursor = {i: 0, j: 0, k: 0};
            this.window = {center: 40, width: 400};
            this._hydrating = false;
            this.prefilledFrom = null;
            this.hidden = new Set();      // labels not drawn
            this.opacity = 0.45;
            this.outline = false;
            this.limit = {on: false, low: null, high: null};
            this._raw = new Map();        // "path|axis|index" -> {dtype, values}
            this._maskVersion = 0;        // bumped on every mask change
            this._lastAxis = {};          // label -> axis it was last painted on
            this.imagePath = null;        // the sequence shown (masks stay on this.path)
            this.readOnly = !!config.readOnly;
        }

        // -- startup -------------------------------------------------------

        async init() {
            this.path = this._volumePath();
            if (!this.path) {
                this._status(`This item has no "${this.config.sourceField}" field naming a volume.`, 'error');
                return;
            }
            const response = await fetch(this._url({info: 1, schema: this.config.schema}));
            const info = await response.json().catch(() => ({}));
            if (!response.ok) {
                this._status(info.error || `The volume could not be loaded (${response.status}).`, 'error');
                return;
            }
            this.info = info;
            this.imagePath = this.path;
            this.affine = info.affine || null;
            [this.nI, this.nJ, this.nK] = info.shape;
            [this.dI, this.dJ, this.dK] = info.spacing;
            this.cursor = {i: Math.floor(this.nI / 2), j: Math.floor(this.nJ / 2),
                           k: Math.floor(this.nK / 2)};
            this._setupWindows(info.windows || []);
            this._renderTags(info.tags || {});
            this._bindToolbar();
            this._buildViews();
            this._restoreFromInput();
            // A read-only display loads its label map too (to be judged), and
            // never saves it.
            if (!this._hasAnything()
                && (this.config.prefillField || this.config.prefillLabelmapField || this.config.prefillModel)) {
                await this._prefill();
            }
            this._setupSequences();
            if (this.config.engine === 'niivue') this._initNiivue();
            this._selectLabel(this.label);
            this._selectTool('navigate');
            this._refreshAll();
            document.addEventListener('potato:themechange', () => this._refreshOverlays());
            window.addEventListener('resize', () => this._layout());
            this._observeStageWidths();
        }

        // The views can be built while #main-content is still display:none (it
        // is shown once the page's first fetches finish). The stage then reads
        // 0 wide, _layout falls back to 300 px and fixes the heights from that,
        // and only a window resize used to lay it out again: the slices stayed
        // stretched across the real width. Lay out again whenever a stage's
        // width changes.
        //
        // _layout sets the stages' heights, and so the page's. With classic
        // (non-overlay) scrollbars that can add a page scrollbar, which makes
        // every stage ~15 px narrower, whose shorter layout removes the
        // scrollbar again: measured at ~180 layouts a second, forever, at the
        // page heights where the scrollbar just appears. A width that goes
        // straight back to the one before last is that flip, not a change, so
        // it is not laid out again. The layout stays at the narrower width
        // (a ~2% horizontal stretch, and stable: no layout re-adds the bar).
        // Known cost, accepted: a real width change that reverses within
        // 250 ms (a panel opened and shut at once) is skipped the same way and
        // stays stretched until the next window resize. No deferred re-check
        // can tell the two apart, because laying out at the wide width is
        // exactly what restarts the flip.
        _observeStageWidths() {
            if (typeof ResizeObserver !== 'function') return;
            if (this._resizeObserver) this._resizeObserver.disconnect();
            const widths = () => Object.values(this.views).map(v => v.stage.clientWidth).join(',');
            let last = widths(), beforeLast = null, laidOutAt = -Infinity;
            this._resizeObserver = new ResizeObserver(() => {
                const now = widths();
                if (now === last) return;
                const t = performance.now();
                if (now === beforeLast && t - laidOutAt < 250) return;
                beforeLast = last;
                last = now;
                laidOutAt = t;
                this._layout();
            });
            Object.values(this.views).forEach(v => this._resizeObserver.observe(v.stage));
        }

        _record() {
            try {
                const el = document.querySelector('[data-instance-json]');
                return el ? JSON.parse(el.getAttribute('data-instance-json')) || {} : {};
            } catch (err) {
                return {};
            }
        }

        _volumePath() {
            // The adjudication page has no item record; it names the volume.
            if (this.config.volumePath) return String(this.config.volumePath);
            const value = this._record()[this.config.sourceField || 'volume'];
            return typeof value === 'string' && value.trim() ? value.trim() : null;
        }

        /** A volume route URL: the shown sequence's, or ``path``'s. */
        _url(params, path) {
            const query = new URLSearchParams(params).toString();
            let source = path || this.imagePath || this.path;
            // A DICOMweb series travels as _dicomweb/<server>/studies/...: the
            // // of dicomweb:// would be merged away in a URL path.
            if (source.startsWith('dicomweb://')) source = '_dicomweb/' + source.slice(11);
            const target = source.split('/').map(encodeURIComponent).join('/');
            return `/media/volume/${target}?${query}`;
        }

        _status(text, kind) {
            const el = this.container.querySelector('.vol-status');
            if (!el) return;
            el.textContent = text || '';
            if (kind) el.setAttribute('data-kind', kind); else el.removeAttribute('data-kind');
        }

        _setupWindows(windows) {
            // The schema's own presets first: a NIfTI file has no modality
            // header to pick CT or MR presets from.
            windows = (this.config.windowPresets || []).concat(windows);
            this.windows = windows;
            const select = this.container.querySelector('.vol-window-select');
            if (!select) return;
            select.innerHTML = '';
            windows.forEach((w, n) => {
                const option = document.createElement('option');
                option.value = String(n);
                option.textContent = `${w.name} (${Math.round(w.center)}/${Math.round(w.width)})`;
                select.appendChild(option);
            });
            let chosen = 0;
            if (this.config.defaultWindow) {
                const found = windows.findIndex(w => w.name.toLowerCase()
                    === String(this.config.defaultWindow).toLowerCase());
                if (found >= 0) chosen = found;
            }
            select.value = String(chosen);
            if (windows[chosen]) this.window = {center: windows[chosen].center, width: windows[chosen].width};
            if (select._volBound) return;
            select._volBound = true;
            select.addEventListener('change', () => {
                const w = this.windows[Number(select.value)];
                if (w) {
                    this.window = {center: w.center, width: w.width};
                    this._refreshImages();
                    this._niivueWindow();
                }
            });
        }

        // -- the 3D panel (engine: niivue) -----------------------------------

        /**
         * NiiVue renders the volume (sent as canonical NIfTI by the server)
         * and the current masks (built here as a label volume on the same
         * affine) in 3D or as three planes. Display only: painting stays in
         * the slice views, which own the stored masks. Without WebGL 2 or
         * the bundle, the panel says so and the slice views work as usual.
         */
        async _initNiivue() {
            const panel = this.container.querySelector('.vol-3d');
            if (!panel) return;
            const status = panel.querySelector('.vol-3d-status');
            const say = (text, kind) => {
                status.textContent = text || '';
                if (kind) status.dataset.kind = kind; else delete status.dataset.kind;
            };
            const gl2 = (() => {
                try { return !!document.createElement('canvas').getContext('webgl2'); }
                catch (err) { return false; }
            })();
            if (!root.niivue || !gl2) {
                panel.dataset.state = 'unavailable';
                say(!root.niivue ? 'The 3D view could not load its viewer; the slice views work as usual.'
                    : 'The 3D view needs WebGL 2, which this browser does not offer; the slice '
                      + 'views work as usual.', 'error');
                return;
            }
            try {
                say('Loading the 3D view…');
                const nv = new root.niivue.Niivue({backColor: [0, 0, 0, 1], show3Dcrosshair: true,
                                                   dragAndDropEnabled: false, isColorbar: false});
                await nv.attachToCanvas(panel.querySelector('.vol-3d-canvas'));
                if (nv.setRadiologicalConvention) nv.setRadiologicalConvention(true);
                await nv.loadVolumes([{url: this._url({format: 'nii'}, this.path), name: 'volume.nii.gz'}]);
                this.nv = nv;
                this._niivueWindow();
                const mode = panel.querySelector('.vol-3d-mode');
                const apply = () => nv.setSliceType(mode.value === 'multiplanar'
                    ? nv.sliceTypeMultiplanar : nv.sliceTypeRender);
                mode.addEventListener('change', apply);
                apply();
                await this._niivueLabels();
                panel.dataset.state = 'ready';
                say('');
            } catch (err) {
                panel.dataset.state = 'failed';
                say(`The 3D view failed to load (${err.message}); the slice views work as usual.`, 'error');
            }
        }

        _niivueWindow() {
            if (!this.nv || !this.nv.volumes.length) return;
            const v = this.nv.volumes[0];
            v.cal_min = this.window.center - this.window.width / 2;
            v.cal_max = this.window.center + this.window.width / 2;
            this.nv.updateGLVolume();
        }

        _scheduleNiivue() {
            if (!this.nv) return;
            clearTimeout(this._nvTimer);
            this._nvTimer = setTimeout(() => this._niivueLabels(), 400);
        }

        /** The visible labels as one uint16 NIfTI on the volume's grid, each
         * label its value, replacing the previous overlay. */
        async _niivueLabels() {
            const nv = this.nv;
            if (!nv || !root.niivue.NVImage) return;
            const plane = this.nI * this.nJ;
            const data = new Uint16Array(plane * this.nK);
            const shown = this.labels.filter(l => !this.hidden.has(l.name));
            for (const label of shown) {
                const map = this.masks[label.name];
                if (!map) continue;
                const value = label.value || 1;
                for (const k of map.keys()) {
                    const base = k * plane;
                    map.runs(k, (start, end) => data.fill(value, base + start, base + end));
                }
            }
            const buffer = niftiBytes(data, [this.nI, this.nJ, this.nK], [this.dI, this.dJ, this.dK],
                                      this.affine);
            const image = await root.niivue.NVImage.loadFromUrl({url: 'labels.nii', name: 'labels.nii',
                                                                 buffer});
            const sorted = [...shown].sort((a, b) => (a.value || 1) - (b.value || 1));
            const rgb = sorted.map(l => hexToRgb(l.color));
            image.setColormapLabel({R: [0, ...rgb.map(c => c[0])], G: [0, ...rgb.map(c => c[1])],
                                    B: [0, ...rgb.map(c => c[2])], A: [0, ...rgb.map(() => 255)],
                                    I: [0, ...sorted.map(l => l.value || 1)],
                                    labels: ['', ...sorted.map(l => l.name)]});
            image.opacity = this.opacity;
            if (this._nvLabels) nv.removeVolume(this._nvLabels);
            nv.addVolume(image);
            this._nvLabels = image;
            nv.updateGLVolume();
        }

        // -- sequences (T1, FLAIR, ...) on one grid -------------------------

        /**
         * Several volumes of one item on one grid: the viewer shows any of
         * them and the masks, painted in voxel space, stay put. A sequence
         * on another grid (shape, or affine off by more than 0.001 mm) is
         * listed but disabled with the reason, since a mask painted over it
         * would land on other anatomy.
         */
        _setupSequences() {
            const select = this.container.querySelector('.vol-sequence-select');
            const sequences = this.config.sequences || [];
            if (!select || !sequences.length) return;
            const record = this._record();
            sequences.forEach((seq, n) => {
                const option = select.options[n];
                const path = record[seq.field];
                if (!option) return;
                if (typeof path !== 'string' || !path.trim()) {
                    option.disabled = true;
                    option.textContent = `${seq.name} (not in this item)`;
                    return;
                }
                option.dataset.path = path.trim();
                if (option.dataset.path === this.path) option.selected = true;
            });
            select.addEventListener('change', () => this._showSequence(select));
        }

        async _showSequence(select) {
            const option = select.selectedOptions[0];
            const path = option && option.dataset.path;
            if (!path) return;
            if (path === this.path) {
                this.imagePath = this.path;
                this._setupWindows(this.info.windows || []);
                this._refreshImages();
                return;
            }
            const response = await fetch(this._url({info: 1, schema: this.config.schema}, path));
            const info = await response.json().catch(() => ({}));
            const problem = !response.ok ? (info.error || `could not be loaded (${response.status})`)
                : sameGrid(this.info, info);
            if (problem) {
                option.disabled = true;
                option.title = problem;
                select.value = [...select.options].findIndex(o => o.dataset.path === this.imagePath);
                this._status(`${option.textContent.trim()} is not shown: ${problem}.`, 'error');
                return;
            }
            this.imagePath = path;
            this._setupWindows(info.windows || []);
            this._refreshImages();
            this._status(`Showing ${option.textContent.trim()}; the masks are the same voxels.`);
        }

        _renderTags(tags) {
            const list = this.container.querySelector('.vol-tags');
            if (!list) return;
            const entries = Object.entries(tags);
            list.hidden = entries.length === 0;
            list.innerHTML = '';
            for (const [key, value] of entries) {
                const dt = document.createElement('dt');
                dt.textContent = key.replace(/([a-z])([A-Z])/g, '$1 $2');
                const dd = document.createElement('dd');
                dd.textContent = value;
                list.append(dt, dd);
            }
        }

        _bindToolbar() {
            this.container.querySelectorAll('[data-tool]').forEach(button => {
                button.addEventListener('click', () => this._selectTool(button.dataset.tool));
            });
            this.container.querySelectorAll('.vol-label-btn').forEach(button => {
                button.addEventListener('click', () => this._selectLabel(button.dataset.label));
            });
            const interp = this.container.querySelector('[data-action="interpolate"]');
            if (interp) interp.addEventListener('click', () => this.interpolate());
            const undo = this.container.querySelector('[data-action="undo"]');
            if (undo) undo.addEventListener('click', () => this.undo());
            this.brushInput = this.container.querySelector('.vol-brush-size');
            this.container.addEventListener('keydown', event => this._onKey(event));
            const fit = this.container.querySelector('[data-action="fit"]');
            if (fit) fit.addEventListener('click', () => this.fit());
            this.container.querySelectorAll('.vol-label-eye').forEach(button => {
                button.addEventListener('click', () => this._toggleLabel(button.dataset.label));
            });
            const opacity = this.container.querySelector('.vol-opacity-input');
            if (opacity) {
                this.opacity = Number(opacity.value) || this.opacity;
                opacity.addEventListener('input', () => {
                    this.opacity = Number(opacity.value) || 0.45;
                    this._refreshOverlays();
                    this._scheduleNiivue();
                });
            }
            const outline = this.container.querySelector('.vol-outline-input');
            if (outline) outline.addEventListener('change', () => {
                this.outline = outline.checked;
                this._refreshOverlays();
            });
            const limitBox = this.container.querySelector('.vol-limit-input');
            const low = this.container.querySelector('.vol-limit-low');
            const high = this.container.querySelector('.vol-limit-high');
            const readLimit = () => {
                const number = el => (el && el.value !== '' && Number.isFinite(Number(el.value)))
                    ? Number(el.value) : null;
                this.limit = {on: !!(limitBox && limitBox.checked), low: number(low), high: number(high)};
                if (this.limit.on) Object.values(this.views).forEach(v => this._ensureRaw(v));
            };
            [limitBox, low, high].forEach(el => el && el.addEventListener('change', readLimit));
            if (this.info && this.info.range && low && high) {
                low.placeholder = String(Math.round(this.info.range[0]));
                high.placeholder = String(Math.round(this.info.range[1]));
            }
        }

        _toggleLabel(name) {
            if (this.hidden.has(name)) this.hidden.delete(name); else this.hidden.add(name);
            this.container.querySelectorAll('.vol-label-eye').forEach(b => {
                if (b.dataset.label !== name) return;
                // A toggle: one label ("Show Lesion"), the state in aria-pressed.
                b.setAttribute('aria-pressed', this.hidden.has(name) ? 'false' : 'true');
            });
            this._refreshOverlays();
            this._scheduleNiivue();
        }

        _selectTool(tool) {
            if (!(this.config.tools || []).includes(tool)) return;
            this.tool = tool;
            this._polygon = null;
            this.container.querySelectorAll('[data-tool]').forEach(b =>
                b.setAttribute('aria-pressed', b.dataset.tool === tool ? 'true' : 'false'));
            this.container.setAttribute('data-active-tool', tool);
            this._refreshOverlays();
        }

        _selectLabel(name) {
            if (!this.labels.some(l => l.name === name)) return;
            this.label = name;
            this.container.querySelectorAll('.vol-label-btn').forEach(b =>
                b.setAttribute('aria-pressed', b.dataset.label === name ? 'true' : 'false'));
        }

        _onKey(event) {
            if (event.target.matches('input, select, textarea')) return;
            const key = event.key;
            if ((event.ctrlKey || event.metaKey) && key.toLowerCase() === 'z') {
                event.preventDefault();
                this.undo();
                return;
            }
            if (event.ctrlKey || event.metaKey || event.altKey) return;
            const view = this._focusedView();
            if (view && (key === 'ArrowUp' || key === 'ArrowDown' || key === 'PageUp' || key === 'PageDown')) {
                event.preventDefault();
                this._step(view.axis, (key === 'ArrowUp' || key === 'PageUp') ? 1 : -1);
                return;
            }
            if (key === 'Escape' && this._polygon) { this._polygon = null; this._refreshOverlays(); return; }
            if (this.tool === 'skeleton' && key === 'Escape' && this.selectedNode) {
                // The next node starts a new tree.
                this.selectedNode = null;
                this._refreshOverlays();
                this._status('No node selected: the next node starts a new tree.');
                return;
            }
            if (this.tool === 'skeleton' && (key === 'Delete' || key === 'Backspace') && this.selectedNode) {
                event.preventDefault();
                this._removeNode(this.selectedNode);
                return;
            }
            if (key === 'Enter' && this._polygon) { this._closePolygon(); event.preventDefault(); return; }
            // Zoom keys, unless a label claims the key.
            const labelKey = this.labels.some(l => l.key_value != null
                && String(l.key_value).toLowerCase() === key.toLowerCase());
            if (view && !labelKey && (key === '+' || key === '=' || key === '-' || key === '0')) {
                event.preventDefault();
                if (key === '0') this.fit();
                else this._zoomAt(view, key === '-' ? 1 / 1.25 : 1.25, null);
                return;
            }
            // preventDefault on each key used here, or a radio label bound to
            // the same key ticks too: Potato's label shortcuts skip only a
            // key something already took.
            const lower = key.toLowerCase();
            if (lower === 'i') { event.preventDefault(); this.interpolate(); return; }
            for (const [tool, k] of Object.entries(this.config.toolKeys || {})) {
                if (k === lower) { event.preventDefault(); this._selectTool(tool); return; }
            }
            const label = this.labels.find(l => l.key_value != null && l.key_value !== ''
                && String(l.key_value).toLowerCase() === lower);
            if (label) { event.preventDefault(); this._selectLabel(label.name); }
        }

        _focusedView() {
            const active = document.activeElement;
            for (const view of Object.values(this.views)) {
                if (view.stage === active || view.stage.contains(active)) return view;
            }
            return this.views.axial || Object.values(this.views)[0];
        }

        // -- views ---------------------------------------------------------

        _dims(axis) {
            // [columns, rows, column mm, row mm, slice count]
            if (axis === 'axial') return [this.nI, this.nJ, this.dI, this.dJ, this.nK];
            if (axis === 'coronal') return [this.nI, this.nK, this.dI, this.dK, this.nJ];
            return [this.nJ, this.nK, this.dJ, this.dK, this.nI];
        }

        _index(axis) {
            return axis === 'axial' ? this.cursor.k : axis === 'coronal' ? this.cursor.j : this.cursor.i;
        }

        _setIndex(axis, value) {
            const [, , , , count] = this._dims(axis);
            const v = Math.max(0, Math.min(count - 1, Math.round(value)));
            if (axis === 'axial') this.cursor.k = v;
            else if (axis === 'coronal') this.cursor.j = v;
            else this.cursor.i = v;
        }

        _buildViews() {
            this.container.querySelectorAll('.vol-view').forEach(el => {
                const axis = el.dataset.axis;
                const view = {
                    axis, el,
                    stage: el.querySelector('.vol-stage'),
                    image: el.querySelector('.vol-image'),
                    overlay: el.querySelector('.vol-overlay'),
                    slider: el.querySelector('.vol-slider'),
                    label: el.querySelector('.vol-slice-label'),
                    img: new Image(),
                    zoom: 1, panX: 0, panY: 0,
                };
                const [, , , , count] = this._dims(axis);
                view.slider.max = String(count - 1);
                view.slider.addEventListener('input', () => {
                    this._setIndex(axis, Number(view.slider.value));
                    this._refreshView(view);
                    this._refreshCrosshairs();
                });
                view.img.onload = () => this._drawImage(view);
                view.stage.addEventListener('wheel', event => {
                    event.preventDefault();
                    if (event.ctrlKey || event.metaKey) {
                        this._zoomAt(view, event.deltaY < 0 ? 1.15 : 1 / 1.15, event);
                    } else {
                        this._step(axis, event.deltaY < 0 ? 1 : -1);
                    }
                }, {passive: false});
                view.overlay.addEventListener('pointerleave', () => this._readout(null));
                view.overlay.addEventListener('pointerdown', e => this._pointerDown(view, e));
                view.overlay.addEventListener('pointermove', e => this._pointerMove(view, e));
                view.overlay.addEventListener('pointerup', e => this._pointerUp(view, e));
                view.overlay.addEventListener('pointercancel', e => this._pointerUp(view, e));
                view.overlay.addEventListener('dblclick', () => { if (this._polygon) this._closePolygon(); });
                view.overlay.addEventListener('contextmenu', e => e.preventDefault());
                this.views[axis] = view;
            });
            this._layout();
        }

        _layout() {
            for (const view of Object.values(this.views)) {
                const [cols, rows, cmm, rmm] = this._dims(view.axis);
                const available = Math.max(160, view.stage.clientWidth || 300);
                const aspect = (rows * rmm) / (cols * cmm);
                const width = Math.round(available);
                const height = Math.round(available * aspect);
                for (const canvas of [view.image, view.overlay]) {
                    canvas.width = width;
                    canvas.height = height;
                    canvas.style.height = `${height}px`;
                }
                view.stage.style.height = `${height}px`;
                this._clampPan(view);
                if (view.img.complete && view.img.naturalWidth) this._drawImage(view);
            }
            this._refreshOverlays();
        }

        _step(axis, delta) {
            this._setIndex(axis, this._index(axis) + delta);
            const view = this.views[axis];
            if (view) this._refreshView(view);
            this._refreshCrosshairs();
        }

        _refreshAll() {
            for (const view of Object.values(this.views)) this._refreshView(view);
        }

        _refreshImages() {
            clearTimeout(this._imageTimer);
            this._imageTimer = setTimeout(() => {
                for (const view of Object.values(this.views)) this._loadImage(view);
            }, 60);
        }

        _refreshOverlays() {
            for (const view of Object.values(this.views)) this._drawOverlay(view);
        }

        _refreshCrosshairs() { this._refreshOverlays(); }

        _refreshView(view) {
            const index = this._index(view.axis);
            const [, , , , count] = this._dims(view.axis);
            view.slider.value = String(index);
            view.label.textContent = `${index + 1} / ${count}`;
            this._loadImage(view);
            this._drawOverlay(view);
            if (this.limit.on) this._ensureRaw(view);
        }

        _sliceUrl(axis, index) {
            return this._url({axis, index, wc: this.window.center.toFixed(1),
                              ww: this.window.width.toFixed(1)});
        }

        _loadImage(view) {
            view.img.src = this._sliceUrl(view.axis, this._index(view.axis));
            this._prefetch(view);
        }

        /** Warm the browser cache with the slices either side, so stepping
         * through a stack does not wait on the server for each one. */
        _prefetch(view) {
            clearTimeout(view.prefetchTimer);
            view.prefetchTimer = setTimeout(() => {
                const [, , , , count] = this._dims(view.axis);
                const index = this._index(view.axis);
                view.prefetched = [];
                for (const delta of [1, -1, 2, -2]) {
                    const n = index + delta;
                    if (n < 0 || n >= count) continue;
                    const image = new Image();
                    image.src = this._sliceUrl(view.axis, n);
                    view.prefetched.push(image);
                }
            }, 150);
        }

        _drawImage(view) {
            const ctx = view.image.getContext('2d');
            ctx.setTransform(1, 0, 0, 1, 0, 0);
            ctx.fillStyle = '#000';
            ctx.fillRect(0, 0, view.image.width, view.image.height);
            ctx.setTransform(view.zoom, 0, 0, view.zoom, view.panX, view.panY);
            ctx.imageSmoothingEnabled = false;
            ctx.drawImage(view.img, 0, 0, view.image.width, view.image.height);
            ctx.setTransform(1, 0, 0, 1, 0, 0);
        }

        // -- zoom and pan ----------------------------------------------------

        /** Zoom a view by ``factor`` about the pointer (or the crosshair). */
        _zoomAt(view, factor, event) {
            const zoom = Math.max(1, Math.min(16, view.zoom * factor));
            let x, y;
            if (event) {
                const rect = view.overlay.getBoundingClientRect();
                x = (event.clientX - rect.left) * view.overlay.width / rect.width;
                y = (event.clientY - rect.top) * view.overlay.height / rect.height;
            } else {
                const [c, r] = this._toScreen(view, this.cursor.i, this.cursor.j, this.cursor.k);
                const [cols, rows] = this._dims(view.axis);
                x = (c + 0.5) / cols * view.overlay.width * view.zoom + view.panX;
                y = (r + 0.5) / rows * view.overlay.height * view.zoom + view.panY;
            }
            // Keep the point under the pointer where it is.
            view.panX = x - (x - view.panX) * zoom / view.zoom;
            view.panY = y - (y - view.panY) * zoom / view.zoom;
            view.zoom = zoom;
            this._clampPan(view);
            this._drawImage(view);
            this._drawOverlay(view);
        }

        _clampPan(view) {
            const w = view.overlay.width, h = view.overlay.height;
            view.panX = Math.min(0, Math.max(w - w * view.zoom, view.panX));
            view.panY = Math.min(0, Math.max(h - h * view.zoom, view.panY));
        }

        /** Every view back to the whole slice. */
        fit() {
            for (const view of Object.values(this.views)) {
                view.zoom = 1; view.panX = 0; view.panY = 0;
                this._drawImage(view);
                this._drawOverlay(view);
            }
        }

        // -- intensities: readout and the limited brush ----------------------

        _rawKey(view) {
            return `${this.imagePath}|${view.axis}|${this._index(view.axis)}`;
        }

        _rawFor(view) {
            return this._raw.get(this._rawKey(view)) || null;
        }

        /** Fetch a view's slice values (unwindowed) once; a few are kept. */
        _ensureRaw(view) {
            const key = this._rawKey(view);
            if (this._raw.has(key) || (this._rawLoading || new Set()).has(key)) return;
            this._rawLoading = this._rawLoading || new Set();
            this._rawLoading.add(key);
            fetch(this._url({axis: view.axis, index: this._index(view.axis), raw: 1}))
                .then(r => r.ok ? r.arrayBuffer().then(buf => ({buf, dtype: r.headers.get('X-Volume-Dtype')})) : null)
                .then(got => {
                    if (!got) return;
                    const values = got.dtype === 'i2' ? new Int16Array(got.buf) : new Float32Array(got.buf);
                    this._raw.set(key, values);
                    while (this._raw.size > 12) this._raw.delete(this._raw.keys().next().value);
                })
                .catch(() => { /* the readout shows no value */ })
                .finally(() => this._rawLoading.delete(key));
        }

        _value(view, col, row) {
            const values = this._rawFor(view);
            const [cols, rows] = this._dims(view.axis);
            if (!values || col < 0 || row < 0 || col >= cols || row >= rows) return null;
            return values[row * cols + col];
        }

        /** Voxel, millimetres (RAS) and value under the pointer. */
        _readout(view, event) {
            const el = this.container.querySelector('.vol-readout');
            if (!el) return;
            if (!view || !event) { el.textContent = ''; return; }
            const [colF, rowF] = this._eventCell(view, event);
            const col = Math.floor(colF), row = Math.floor(rowF);
            const [cols, rows] = this._dims(view.axis);
            if (col < 0 || row < 0 || col >= cols || row >= rows) { el.textContent = ''; return; }
            const [i, j, k] = this._toVoxel(view, col, row);
            let text = `Voxel ${i}, ${j}, ${k}`;
            const mm = this._mm([i, j, k]);
            if (mm) {
                const axis = (v, pos, neg) => `${v >= 0 ? pos : neg} ${Math.abs(v).toFixed(1)}`;
                text += ` · ${axis(mm[0], 'R', 'L')} ${axis(mm[1], 'A', 'P')} ${axis(mm[2], 'S', 'I')} mm`;
            }
            const value = this._value(view, col, row);
            if (value === null) {
                clearTimeout(this._readoutTimer);
                this._readoutTimer = setTimeout(() => this._ensureRaw(view), 120);
            } else {
                text += ` · value ${Number.isInteger(value) ? value : value.toPrecision(5)}`;
            }
            el.textContent = text;
        }

        /** RAS millimetres of a (fractional) voxel, from the canonical affine. */
        _mm([i, j, k]) {
            const a = this.affine;
            if (!a) return null;
            return [0, 1, 2].map(r => a[r][0] * i + a[r][1] * j + a[r][2] * k + a[r][3]);
        }

        _lengthMm(p, q) {
            const a = this.affine;
            const d = [q[0] - p[0], q[1] - p[1], q[2] - p[2]];
            if (!a) return Math.hypot(d[0] * this.dI, d[1] * this.dJ, d[2] * this.dK);
            const v = [0, 1, 2].map(r => a[r][0] * d[0] + a[r][1] * d[1] + a[r][2] * d[2]);
            return Math.hypot(...v);
        }

        // -- coordinates ---------------------------------------------------

        _toVoxel(view, col, row) {
            const index = this._index(view.axis);
            if (view.axis === 'axial') return [this.nI - 1 - col, this.nJ - 1 - row, index];
            if (view.axis === 'coronal') return [this.nI - 1 - col, index, this.nK - 1 - row];
            return [index, this.nJ - 1 - col, this.nK - 1 - row];
        }

        _toScreen(view, i, j, k) {
            if (view.axis === 'axial') return [this.nI - 1 - i, this.nJ - 1 - j];
            if (view.axis === 'coronal') return [this.nI - 1 - i, this.nK - 1 - k];
            return [this.nJ - 1 - j, this.nK - 1 - k];
        }

        /** The (fractional) screen cell under a pointer event, through the
         * view's zoom and pan. */
        _eventCell(view, event) {
            const rect = view.overlay.getBoundingClientRect();
            const [cols, rows] = this._dims(view.axis);
            const x = (event.clientX - rect.left) * view.overlay.width / rect.width;
            const y = (event.clientY - rect.top) * view.overlay.height / rect.height;
            const col = (x - view.panX) / view.zoom / view.overlay.width * cols;
            const row = (y - view.panY) / view.zoom / view.overlay.height * rows;
            return [col, row];
        }

        // -- masks ---------------------------------------------------------

        /** The plane of ``label``'s axial slice ``k`` to paint into (see
         * LabelSlices); ``compact()`` folds it back. */
        _slice(label, k, create) {
            let map = this.masks[label];
            if (!map) {
                if (!create) return null;
                map = this.masks[label] = new LabelSlices(this.nI * this.nJ);
            }
            return map.plane(k, create);
        }

        _compactMasks() {
            for (const map of Object.values(this.masks)) map.compact();
        }

        /** An undo step. The slices' counts are shared, not copied: they are
         * never changed in place, so a step costs one entry per slice. */
        _snapshot() {
            const copy = {};
            for (const [label, map] of Object.entries(this.masks)) {
                copy[label] = map.clone();
            }
            this.history.push({masks: copy, shapes: JSON.parse(JSON.stringify(this.shapes)),
                               nodes: JSON.parse(JSON.stringify(this.nodes || []))});
            if (this.history.length > 30) this.history.shift();
        }

        undo() {
            const last = this.history.pop();
            if (!last) return;
            this._maskVersion++;
            this.masks = last.masks;
            this.shapes = last.shapes;
            this.nodes = last.nodes || [];
            if (!this.nodes.some(n => n.id === this.selectedNode)) this.selectedNode = null;
            this._renderShapeList();
            this._refreshOverlays();
            this._save();
        }

        _paint(view, col, row, erase) {
            if (!this.label) return;
            // Intensity-limited brush: paint only voxels whose value is in
            // [low, high] (either end may be open). Without the slice's values
            // yet, nothing is painted rather than painting past the limit.
            const limited = this.limit.on && !erase;
            const values = limited ? this._rawFor(view) : null;
            if (limited && !values) {
                this._ensureRaw(view);
                this._status('Loading this slice\'s intensities for the limited brush; paint again in a moment.');
                return;
            }
            const low = this.limit.low, high = this.limit.high;
            this._maskVersion++;
            this._lastAxis[this.label] = view.axis;
            if (this.hidden.has(this.label)) this._toggleLabel(this.label);
            const radius = Number(this.brushInput ? this.brushInput.value : this.config.brushSize) || 2;
            const [, , cmm, rmm] = this._dims(view.axis);
            const unit = Math.min(cmm, rmm);
            const rc = radius * unit / cmm, rr = radius * unit / rmm;
            const [cols, rows] = this._dims(view.axis);
            for (let r = Math.floor(row - rr); r <= Math.ceil(row + rr); r++) {
                if (r < 0 || r >= rows) continue;
                for (let c = Math.floor(col - rc); c <= Math.ceil(col + rc); c++) {
                    if (c < 0 || c >= cols) continue;
                    const dc = (c + 0.5 - col) / rc, dr = (r + 0.5 - row) / rr;
                    if (dc * dc + dr * dr > 1) continue;
                    if (values) {
                        const v = values[r * cols + c];
                        if ((low !== null && v < low) || (high !== null && v > high)) continue;
                    }
                    const [i, j, k] = this._toVoxel(view, c, r);
                    const plane = this._slice(this.label, k, !erase);
                    if (plane) plane[j * this.nI + i] = erase ? 0 : 1;
                }
            }
        }

        /**
         * Paint from the last brush position to (col, row). Pointer events
         * arrive far apart on a fast stroke; painting only at each event
         * left a row of dots. Steps of half the brush radius, in cells.
         */
        _paintTo(view, col, row, erase) {
            const last = this._lastPaint || [col, row];
            const radius = Number(this.brushInput ? this.brushInput.value : this.config.brushSize) || 2;
            const step = Math.max(0.5, radius / 2);
            const n = Math.min(500, Math.ceil(Math.hypot(col - last[0], row - last[1]) / step));
            for (let t = 1; t <= n; t++) {
                this._paint(view, last[0] + (col - last[0]) * t / n, last[1] + (row - last[1]) * t / n, erase);
            }
            if (!n) this._paint(view, col, row, erase);
            this._lastPaint = [col, row];
        }

        _pointerDown(view, event) {
            view.stage.focus();
            const [col, row] = this._eventCell(view, event);
            if (event.button === 1) {
                event.preventDefault();
                this._pan = {view, x: event.clientX, y: event.clientY, panX: view.panX,
                             panY: view.panY, moved: true};
                view.overlay.setPointerCapture(event.pointerId);
                return;
            }
            if (event.button === 2) {
                this._windowDrag = {x: event.clientX, y: event.clientY,
                                    center: this.window.center, width: this.window.width};
                view.overlay.setPointerCapture(event.pointerId);
                return;
            }
            if (event.button !== 0) return;
            if (this.tool === 'navigate' || this.readOnly) {
                // A drag pans; a click (no drag) moves the crosshair.
                this._pan = {view, x: event.clientX, y: event.clientY, panX: view.panX,
                             panY: view.panY, moved: false, col, row};
                view.overlay.setPointerCapture(event.pointerId);
                return;
            }
            if (this.tool === 'point') {
                this._snapshot();
                const shape = this._shape(view, 'point', [[Math.floor(col), Math.floor(row)]]);
                this.shapes.push(shape);
                this._renderShapeList();
                this._drawOverlay(view);
                this._save();
                return;
            }
            if (this.tool === 'ruler') {
                this._ruler = {view, start: [col, row], end: [col, row]};
                view.overlay.setPointerCapture(event.pointerId);
                return;
            }
            if (this.tool === 'brush' || this.tool === 'eraser') {
                this._snapshot();
                this._painting = view;
                view.overlay.setPointerCapture(event.pointerId);
                this._paint(view, col, row, this.tool === 'eraser');
                this._lastPaint = [col, row];
                this._drawOverlay(view);
                return;
            }
            if (this.tool === 'box') {
                this._box = {view, start: [col, row], end: [col, row]};
                view.overlay.setPointerCapture(event.pointerId);
                return;
            }
            if (this.tool === 'skeleton') {
                this._skeletonClick(view, col, row);
                return;
            }
            if (this.tool === 'polygon') {
                if (!this._polygon || this._polygon.view !== view) {
                    this._polygon = {view, index: this._index(view.axis), points: []};
                }
                this._polygon.points.push([col, row]);
                this._drawOverlay(view);
            }
        }

        _pointerMove(view, event) {
            if (this._pan && this._pan.view === view) {
                const pan = this._pan;
                const rect = view.overlay.getBoundingClientRect();
                const dx = event.clientX - pan.x, dy = event.clientY - pan.y;
                if (!pan.moved && Math.hypot(dx, dy) < 4) return;
                pan.moved = true;
                view.panX = pan.panX + dx * view.overlay.width / rect.width;
                view.panY = pan.panY + dy * view.overlay.height / rect.height;
                this._clampPan(view);
                this._drawImage(view);
                this._drawOverlay(view);
                return;
            }
            if (this._windowDrag) {
                const dx = event.clientX - this._windowDrag.x;
                const dy = event.clientY - this._windowDrag.y;
                const scale = Math.max(1, this._windowDrag.width) / 200;
                this.window = {center: this._windowDrag.center - dy * scale,
                               width: Math.max(1, this._windowDrag.width + dx * scale)};
                this._refreshImages();
                return;
            }
            const [col, row] = this._eventCell(view, event);
            this._readout(view, event);
            if (this._painting === view) {
                this._paintTo(view, col, row, this.tool === 'eraser');
                this._drawOverlay(view);
            } else if (this._box && this._box.view === view) {
                this._box.end = [col, row];
                this._drawOverlay(view);
            } else if (this._ruler && this._ruler.view === view) {
                this._ruler.end = [col, row];
                this._drawOverlay(view);
            }
        }

        _pointerUp(view) {
            if (this._pan && this._pan.view === view) {
                const pan = this._pan;
                this._pan = null;
                if (!pan.moved) {
                    const [i, j, k] = this._toVoxel(view, Math.floor(pan.col), Math.floor(pan.row));
                    this.cursor = {i, j, k};
                    this._refreshAll();
                }
                return;
            }
            if (this._windowDrag) { this._windowDrag = null; return; }
            if (this._ruler && this._ruler.view === view) {
                const {start, end} = this._ruler;
                this._ruler = null;
                if (Math.hypot(end[0] - start[0], end[1] - start[1]) >= 1) {
                    this._snapshot();
                    const shape = this._shape(view, 'ruler', [start, end]);
                    shape.length_mm = Math.round(this._lengthMm(...shape.points) * 100) / 100;
                    this.shapes.push(shape);
                    this._renderShapeList();
                    this._save();
                }
                this._drawOverlay(view);
            }
            if (this._painting === view) {
                this._painting = null;
                this._refreshOverlays();
                this._save();
            }
            if (this._box && this._box.view === view) {
                const {start, end} = this._box;
                this._box = null;
                if (Math.abs(end[0] - start[0]) >= 1 && Math.abs(end[1] - start[1]) >= 1) {
                    this._snapshot();
                    this.shapes.push(this._shape(view, 'box', [start, end]));
                    this._renderShapeList();
                    this._save();
                }
                this._drawOverlay(view);
            }
        }

        // -- skeleton tracing (SWC) ------------------------------------------

        /** A node's slice index along a view's axis. */
        _depth(view, node) {
            const [i, j, k] = node.position;
            return view.axis === 'axial' ? k : view.axis === 'coronal' ? j : i;
        }

        /**
         * Skeleton tool: a click on a node of this slice selects it; a click
         * elsewhere adds a node joined to the selected one, which becomes
         * the selected node, so clicks trace a path and selecting an earlier
         * node starts a branch.
         */
        _skeletonClick(view, col, row) {
            if (!this.label) return;
            const index = this._index(view.axis);
            const [cols] = this._dims(view.axis);
            const near = Math.max(1.5, cols / 80);
            const hit = (this.nodes || []).filter(n => this._depth(view, n) === index).map(n => {
                const [c, r] = this._toScreen(view, ...n.position);
                return {n, d: Math.hypot(c + 0.5 - col, r + 0.5 - row)};
            }).filter(h => h.d <= near).sort((a, b) => a.d - b.d)[0];
            if (hit) {
                this.selectedNode = hit.n.id;
                this._refreshOverlays();
                this._status(`Selected a ${hit.n.label} node: the next node joins it.`);
                return;
            }
            this._snapshot();
            const [i, j, k] = this._toVoxel(view, Math.floor(col), Math.floor(row));
            const radius = Number(this.brushInput ? this.brushInput.value : this.config.brushSize) || 1;
            const parent = (this.nodes || []).some(n => n.id === this.selectedNode) ? this.selectedNode : null;
            const node = {id: newShapeId(), label: this.label, position: [i, j, k], radius, parent};
            this.nodes = this.nodes || [];
            this.nodes.push(node);
            this.selectedNode = node.id;
            this._renderShapeList();
            this._refreshOverlays();
            this._save();
        }

        /** Remove a node; its children join its parent (or become roots). */
        _removeNode(id) {
            const node = (this.nodes || []).find(n => n.id === id);
            if (!node) return;
            this._snapshot();
            this.nodes.forEach(n => { if (n.parent === id) n.parent = node.parent; });
            this.nodes = this.nodes.filter(n => n.id !== id);
            this.selectedNode = node.parent && this.nodes.some(n => n.id === node.parent) ? node.parent : null;
            this._renderShapeList();
            this._refreshOverlays();
            this._save();
        }

        _closePolygon() {
            const poly = this._polygon;
            this._polygon = null;
            if (poly && poly.points.length >= 3 && this.label) {
                this._snapshot();
                // A closed polygon paints its region into the label's mask on
                // this slice. Stored as a shape, it reached neither the NIfTI
                // nor the DICOM SEG mask nor Dice, though on a segmentation
                // scheme it reads as a way to paint a region.
                this._fillPolygon(poly.view, poly.points);
                this._save();
            }
            this._refreshOverlays();
        }

        /** Set every cell whose centre is inside ``points`` (screen cells). */
        _fillPolygon(view, points) {
            this._maskVersion++;
            this._lastAxis[this.label] = view.axis;
            const [cols, rows] = this._dims(view.axis);
            const xs = points.map(p => p[0]), ys = points.map(p => p[1]);
            const c0 = Math.max(0, Math.floor(Math.min(...xs)));
            const c1 = Math.min(cols - 1, Math.ceil(Math.max(...xs)));
            const r0 = Math.max(0, Math.floor(Math.min(...ys)));
            const r1 = Math.min(rows - 1, Math.ceil(Math.max(...ys)));
            let filled = 0;
            for (let r = r0; r <= r1; r++) {
                const y = r + 0.5;
                for (let c = c0; c <= c1; c++) {
                    if (!polygonContains(points, c + 0.5, y)) continue;
                    const [i, j, k] = this._toVoxel(view, c, r);
                    const plane = this._slice(this.label, k, true);
                    plane[j * this.nI + i] = 1;
                    filled++;
                }
            }
            return filled;
        }

        _shape(view, type, screenPoints) {
            return {
                // An id the server merges a shared answer by, unique across
                // browsers (see newShapeId).
                id: newShapeId(),
                label: this.label, axis: view.axis, index: this._index(view.axis), type,
                points: screenPoints.map(([c, r]) => {
                    const [i, j, k] = this._toVoxel(view, c, r);
                    return [Math.round(i * 100) / 100, Math.round(j * 100) / 100,
                            Math.round(k * 100) / 100];
                }),
            };
        }

        _renderShapeList() {
            const list = this.container.querySelector('.vol-shapes');
            if (!list) return;
            list.innerHTML = '';
            const nodes = this.nodes || [];
            if (nodes.length) {
                const ids = new Set(nodes.map(n => n.id));
                const roots = nodes.filter(n => !n.parent || !ids.has(n.parent)).length;
                const item = document.createElement('li');
                item.className = 'vol-skeleton-summary';
                item.textContent = `Skeleton: ${nodes.length} node${nodes.length === 1 ? '' : 's'} in `
                    + `${roots} tree${roots === 1 ? '' : 's'}`;
                list.appendChild(item);
            }
            this.shapes.forEach((shape, n) => {
                const item = document.createElement('li');
                const go = document.createElement('button');
                go.type = 'button';
                go.className = 'vol-shape-go';
                const what = shape.type === 'ruler' && shape.length_mm != null
                    ? `ruler ${shape.length_mm} mm` : shape.type;
                go.textContent = `${shape.label}: ${what} on ${shape.axis} ${shape.index + 1}`;
                go.addEventListener('click', () => {
                    this._setIndex(shape.axis, shape.index);
                    this._refreshAll();
                });
                const remove = document.createElement('button');
                remove.type = 'button';
                remove.className = 'vol-shape-remove';
                remove.textContent = 'Remove';
                remove.setAttribute('aria-label', `Remove ${go.textContent}`);
                remove.addEventListener('click', () => {
                    this._snapshot();
                    this.shapes.splice(n, 1);
                    this._renderShapeList();
                    this._refreshOverlays();
                    this._save();
                });
                item.append(go, remove);
                list.appendChild(item);
            });
        }

        // -- overlays ------------------------------------------------------

        /**
         * The masks of one view's current slice as a cols x rows canvas,
         * composed once per (slice, mask version, display settings) and
         * reused for crosshair moves, zoom and pan. Reads the mask planes
         * directly by index, per the mapping at the top of this file.
         */
        _maskLayer(view) {
            const [cols, rows] = this._dims(view.axis);
            const index = this._index(view.axis);
            const key = [index, this._maskVersion, this.opacity, this.outline,
                         [...this.hidden].join('\u0001'), this._layersVersion || 0,
                         [...(this.layerShown || [])].join('\u0001'), !!this.heat].join('|');
            if (view.maskKey === key) return view.maskCanvas;
            const image = new ImageData(cols, rows);
            const alpha = Math.round(255 * this.opacity);
            const cell = new Uint8Array(cols * rows);
            let any = false;
            for (const label of this.labels) {
                if (this.hidden.has(label.name)) continue;
                const map = this.masks[label.name];
                if (!map || !map.size) continue;
                cell.fill(0);
                if (!this._sliceInto(cell, map, view.axis, index, cols, rows)) continue;
                const [red, green, blue] = hexToRgb(label.color);
                for (let r = 0; r < rows; r++) {
                    for (let c = 0; c < cols; c++) {
                        const n = r * cols + c;
                        if (!cell[n]) continue;
                        if (this.outline && c > 0 && r > 0 && c < cols - 1 && r < rows - 1
                            && cell[n - 1] && cell[n + 1] && cell[n - cols] && cell[n + cols]) continue;
                        const p = n * 4;
                        image.data[p] = red; image.data[p + 1] = green; image.data[p + 2] = blue;
                        image.data[p + 3] = this.outline ? 255 : alpha;
                        any = true;
                    }
                }
            }
            if (this.layers && this.layers.length) {
                any = this._drawLayers(image, view.axis, index, cols, rows) || any;
            }
            const canvas = view.maskCanvas || (view.maskCanvas = document.createElement('canvas'));
            canvas.width = cols; canvas.height = rows;
            canvas.getContext('2d').putImageData(image, 0, 0);
            view.maskKey = key;
            view.maskAny = any;
            return canvas;
        }

        /** Mark in ``cell`` (cols x rows, screen order) the voxels of one
         * label's ``map`` on a view's slice. Returns whether any were set. */
        _sliceInto(cell, map, axis, index, cols, rows) {
            // Walks the runs of set voxels rather than expanding slices: a
            // coronal or sagittal view reads one line from every axial slice.
            const nI = this.nI, nJ = this.nJ, nK = this.nK;
            let found = false;
            if (axis === 'axial') {
                if (!map.has(index)) return false;
                map.runs(index, (start, end) => {
                    for (let p = start; p < end; p++) {
                        const j = (p / nI) | 0, i = p - j * nI;
                        cell[(nJ - 1 - j) * cols + (nI - 1 - i)] = 1;
                    }
                    found = true;
                });
                return found;
            }
            for (const k of map.keys()) {
                if (k < 0 || k >= nK) continue;
                const r = nK - 1 - k;
                if (axis === 'coronal') {
                    // Row j = index of the slice: positions [index*nI, index*nI + nI).
                    const lo = index * nI, hi = lo + nI;
                    map.runs(k, (start, end) => {
                        const a = Math.max(start, lo), b = Math.min(end, hi);
                        for (let p = a; p < b; p++) {
                            cell[r * cols + (nI - 1 - (p - lo))] = 1;
                            found = true;
                        }
                    });
                } else {
                    // Column i = index: positions j*nI + index, one per row j.
                    map.runs(k, (start, end) => {
                        let j = Math.ceil((start - index) / nI);
                        for (let p = j * nI + index; p < end; p += nI, j++) {
                            if (j < 0 || j >= nJ) continue;
                            cell[r * cols + (nJ - 1 - j)] = 1;
                            found = true;
                        }
                    });
                }
            }
            return found;
        }

        // -- reader layers (adjudication) -------------------------------------

        /**
         * Other people's masks, shown under the editable ones: each reader's
         * outline in their own colour, and a disagreement heat map (voxels
         * some readers labelled and others did not, warmer where they split
         * more evenly). Display only: they are never saved.
         * ``layers`` is ``[{name, color, masks: {label: {k: rle}}}]``.
         */
        setLayers(layers) {
            const size = this.nI * this.nJ;
            this.layers = (layers || []).map(layer => {
                const maps = {};
                for (const [label, slices] of Object.entries(layer.masks || {})) {
                    maps[label] = LabelSlices.fromStored(slices, size);
                }
                return {name: layer.name, color: layer.color, maps};
            });
            this.layerShown = new Set(this.layers.map(l => l.name));
            this._layersVersion = (this._layersVersion || 0) + 1;
            this._refreshOverlays();
        }

        showLayer(name, shown) {
            if (!this.layerShown) return;
            if (shown) this.layerShown.add(name); else this.layerShown.delete(name);
            this._refreshOverlays();
        }

        showHeat(shown) {
            this.heat = !!shown;
            this._refreshOverlays();
        }

        _drawLayers(image, axis, index, cols, rows) {
            let any = false;
            const counts = this.heat ? new Uint8Array(cols * rows) : null;
            const cell = new Uint8Array(cols * rows);
            for (const layer of this.layers) {
                cell.fill(0);
                let found = false;
                for (const map of Object.values(layer.maps)) {
                    found = this._sliceInto(cell, map, axis, index, cols, rows) || found;
                }
                if (!found) continue;
                if (counts) for (let n = 0; n < cell.length; n++) counts[n] += cell[n];
                if (!this.layerShown.has(layer.name)) continue;
                const [red, green, blue] = hexToRgb(layer.color);
                for (let r = 0; r < rows; r++) {
                    for (let c = 0; c < cols; c++) {
                        const n = r * cols + c;
                        if (!cell[n]) continue;
                        if (c > 0 && r > 0 && c < cols - 1 && r < rows - 1
                            && cell[n - 1] && cell[n + 1] && cell[n - cols] && cell[n + cols]) continue;
                        const p = n * 4;
                        image.data[p] = red; image.data[p + 1] = green; image.data[p + 2] = blue;
                        image.data[p + 3] = 255;
                        any = true;
                    }
                }
            }
            if (counts) {
                const total = this.layers.length;
                for (let n = 0; n < counts.length; n++) {
                    const k = counts[n];
                    if (!k || k === total) continue;          // all agree: not a disagreement
                    const split = 1 - Math.abs(2 * k / total - 1);    // 1 at an even split
                    const p = n * 4;
                    image.data[p] = 255; image.data[p + 1] = Math.round(220 * (1 - split));
                    image.data[p + 2] = 0; image.data[p + 3] = 90 + Math.round(120 * split);
                    any = true;
                }
            }
            return any;
        }

        /** Replace the editable masks (the adjudicator's starting point). */
        loadMasks(masks) {
            this._snapshot();
            this.masks = {};
            this._loadMasks(masks || {});
            this._refreshOverlays();
            this._save();
        }

        _drawOverlay(view) {
            const canvas = view.overlay;
            const ctx = canvas.getContext('2d');
            ctx.setTransform(1, 0, 0, 1, 0, 0);
            ctx.clearRect(0, 0, canvas.width, canvas.height);
            const [cols, rows] = this._dims(view.axis);
            const index = this._index(view.axis);
            const sx = canvas.width / cols, sy = canvas.height / rows;
            // Everything below is drawn in slice coordinates; the zoom and
            // pan are one transform, so a stroke lands where the image shows.
            ctx.setTransform(view.zoom, 0, 0, view.zoom, view.panX, view.panY);

            const layer = this._maskLayer(view);
            if (view.maskAny) {
                ctx.imageSmoothingEnabled = false;
                ctx.drawImage(layer, 0, 0, canvas.width, canvas.height);
            }

            // Boxes and polygons on this slice.
            ctx.lineWidth = 2 / view.zoom;
            for (const shape of this.shapes) {
                if (shape.axis !== view.axis || shape.index !== index) continue;
                if (this.hidden.has(shape.label)) continue;
                const label = this.labels.find(l => l.name === shape.label);
                ctx.strokeStyle = label ? label.color : '#e6553a';
                const pts = shape.points.map(([i, j, k]) => this._toScreen(view, i, j, k));
                ctx.beginPath();
                if (shape.type === 'point') {
                    const [c, r] = pts[0];
                    const x = (c + 0.5) * sx, y = (r + 0.5) * sy, arm = 6 / view.zoom;
                    ctx.moveTo(x - arm, y); ctx.lineTo(x + arm, y);
                    ctx.moveTo(x, y - arm); ctx.lineTo(x, y + arm);
                } else if (shape.type === 'ruler') {
                    const [a, b] = pts;
                    ctx.moveTo(a[0] * sx, a[1] * sy); ctx.lineTo(b[0] * sx, b[1] * sy);
                    if (shape.length_mm != null) {
                        ctx.fillStyle = ctx.strokeStyle;
                        ctx.font = `${12 / view.zoom}px sans-serif`;
                        ctx.fillText(`${shape.length_mm} mm`, b[0] * sx + 4 / view.zoom, b[1] * sy);
                    }
                } else if (shape.type === 'box') {
                    const [a, b] = pts;
                    ctx.rect(Math.min(a[0], b[0]) * sx, Math.min(a[1], b[1]) * sy,
                             Math.abs(b[0] - a[0]) * sx, Math.abs(b[1] - a[1]) * sy);
                } else {
                    pts.forEach(([c, r], n) => n ? ctx.lineTo(c * sx, r * sy) : ctx.moveTo(c * sx, r * sy));
                    ctx.closePath();
                }
                ctx.stroke();
            }
            if (this._box && this._box.view === view) {
                const {start, end} = this._box;
                ctx.setLineDash([4, 3]);
                ctx.strokeStyle = '#ffffff';
                ctx.strokeRect(Math.min(start[0], end[0]) * sx, Math.min(start[1], end[1]) * sy,
                               Math.abs(end[0] - start[0]) * sx, Math.abs(end[1] - start[1]) * sy);
                ctx.setLineDash([]);
            }
            if (this._ruler && this._ruler.view === view) {
                const {start, end} = this._ruler;
                ctx.strokeStyle = '#ffffff';
                ctx.beginPath();
                ctx.moveTo(start[0] * sx, start[1] * sy);
                ctx.lineTo(end[0] * sx, end[1] * sy);
                ctx.stroke();
                const a = this._toVoxel(view, ...start), b = this._toVoxel(view, ...end);
                ctx.fillStyle = '#ffffff';
                ctx.font = `${12 / view.zoom}px sans-serif`;
                ctx.fillText(`${this._lengthMm(a, b).toFixed(1)} mm`, end[0] * sx + 4 / view.zoom, end[1] * sy);
            }
            if (this._polygon && this._polygon.view === view) {
                ctx.strokeStyle = '#ffffff';
                ctx.beginPath();
                this._polygon.points.forEach(([c, r], n) =>
                    n ? ctx.lineTo(c * sx, r * sy) : ctx.moveTo(c * sx, r * sy));
                ctx.stroke();
            }

            // Skeleton: nodes and edges within a few slices of this one,
            // fainter with distance; the selected node has a white ring.
            const nodes = this.nodes || [];
            if (nodes.length) {
                const byId = new Map(nodes.map(n => [n.id, n]));
                const reach = 3;
                const colorOf = n => (this.labels.find(l => l.name === n.label) || {}).color || '#e6553a';
                const alpha = n => Math.max(0.15, 1 - Math.abs(this._depth(view, n) - index) / (reach + 1));
                ctx.lineWidth = 2 / view.zoom;
                for (const n of nodes) {
                    const p = n.parent && byId.get(n.parent);
                    if (!p) continue;
                    if (Math.abs(this._depth(view, n) - index) > reach
                        && Math.abs(this._depth(view, p) - index) > reach) continue;
                    const [c1, r1] = this._toScreen(view, ...n.position);
                    const [c2, r2] = this._toScreen(view, ...p.position);
                    ctx.globalAlpha = Math.max(alpha(n), alpha(p));
                    ctx.strokeStyle = colorOf(n);
                    ctx.beginPath();
                    ctx.moveTo((c1 + 0.5) * sx, (r1 + 0.5) * sy);
                    ctx.lineTo((c2 + 0.5) * sx, (r2 + 0.5) * sy);
                    ctx.stroke();
                }
                for (const n of nodes) {
                    if (Math.abs(this._depth(view, n) - index) > reach) continue;
                    const [c, r] = this._toScreen(view, ...n.position);
                    ctx.globalAlpha = alpha(n);
                    ctx.fillStyle = colorOf(n);
                    ctx.beginPath();
                    ctx.arc((c + 0.5) * sx, (r + 0.5) * sy, Math.max(3, n.radius * sx), 0, Math.PI * 2);
                    ctx.fill();
                    if (n.id === this.selectedNode) {
                        ctx.strokeStyle = '#ffffff';
                        ctx.stroke();
                    }
                }
                ctx.globalAlpha = 1;
            }

            // Crosshair: where the other two views cut this one.
            const [ci, cj, ck] = [this.cursor.i, this.cursor.j, this.cursor.k];
            const [hc, hr] = this._toScreen(view, ci, cj, ck);
            ctx.strokeStyle = 'rgba(250, 204, 21, 0.55)';
            ctx.lineWidth = 1 / view.zoom;
            ctx.beginPath();
            ctx.moveTo((hc + 0.5) * sx, 0); ctx.lineTo((hc + 0.5) * sx, canvas.height);
            ctx.moveTo(0, (hr + 0.5) * sy); ctx.lineTo(canvas.width, (hr + 0.5) * sy);
            ctx.stroke();
            ctx.setTransform(1, 0, 0, 1, 0, 0);
        }

        // -- interpolation and prefill --------------------------------------

        /**
         * Fill the slices between painted slices of the selected label,
         * along the axis it was last painted on: an annotator who outlines
         * every fifth coronal slice gets the coronal slices between filled.
         * The server works on 2D planes of any shape, so each axis sends its
         * own planes (rows x columns as that view shows them, in voxel order).
         */
        async interpolate() {
            const map = this.masks[this.label];
            const axis = this._lastAxis[this.label] || 'axial';
            const nI = this.nI, nJ = this.nJ, nK = this.nK;
            // A plane per slice along ``axis``: [width, height, count] and the
            // voxel of each plane cell.
            const geometry = {
                axial: [nI, nJ, nK, (n, r, c) => [c, r, n]],
                coronal: [nI, nK, nJ, (n, r, c) => [c, n, r]],
                sagittal: [nJ, nK, nI, (n, r, c) => [n, c, r]],
            }[axis];
            const [width, height, count, voxel] = geometry;
            const planes = {};
            if (map) {
                // Scatter each axial slice's set voxels into the planes along
                // ``axis`` (the inverse of ``voxel``).
                const place = {
                    axial: (i, j, k) => [k, j, i],
                    coronal: (i, j, k) => [j, k, i],
                    sagittal: (i, j, k) => [i, k, j],
                }[axis];
                for (const k of map.keys()) {
                    map.runs(k, (start, end) => {
                        for (let p = start; p < end; p++) {
                            const j = (p / nI) | 0, i = p - j * nI;
                            const [n, r, c] = place(i, j, k);
                            if (n < 0 || n >= count) continue;
                            const plane = planes[n] || (planes[n] = new Uint8Array(width * height));
                            plane[r * width + c] = 1;
                        }
                    });
                }
            }
            if (Object.keys(planes).length < 2) {
                this._status(`Paint ${this.label} on at least two ${axis} slices to interpolate between them.`);
                return;
            }
            const slices = {};
            for (const [n, plane] of Object.entries(planes)) slices[n] = rleEncode(plane);
            const response = await fetch('/media/volume-tools/interpolate', {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({shape: [width, height, count], slices}),
            });
            const body = await response.json().catch(() => ({}));
            if (!response.ok) {
                this._status(body.error || 'Interpolation failed.', 'error');
                return;
            }
            const filled = Object.entries(body.filled || {});
            // Outlines that do not overlap blend to nothing in the middle;
            // say so rather than leaving an unexplained hole.
            const gaps = (body.gaps || []).map(g => {
                const span = g.empty.length > 1
                    ? `${g.empty[0] + 1}–${g.empty[g.empty.length - 1] + 1}` : `${g.empty[0] + 1}`;
                return `slice${g.empty.length > 1 ? 's' : ''} ${span} left empty: the outlines `
                    + `on ${g.from + 1} and ${g.to + 1} do not overlap; paint one between them`;
            });
            if (!filled.length) {
                this._status(gaps.length ? `Nothing filled: ${gaps.join('; ')}.`
                    : 'Nothing to fill: the painted slices have no gaps between them.');
                return;
            }
            this._snapshot();
            this._maskVersion++;
            for (const [n, counts] of filled) {
                const plane = rleDecode(counts, width * height);
                for (let r = 0; r < height; r++) {
                    for (let c = 0; c < width; c++) {
                        if (!plane[r * width + c]) continue;
                        const [i, j, k] = voxel(Number(n), r, c);
                        this._slice(this.label, k, true)[j * nI + i] = 1;
                    }
                }
            }
            this._compactMasks();
            this._status(`Filled ${filled.length} ${axis} slice${filled.length === 1 ? '' : 's'} of `
                + `${this.label}. ` + (gaps.length ? `${gaps.join('; ')}. ` : '') + 'Undo removes them.');
            this._refreshOverlays();
            this._save();
        }

        /**
         * Start from the item's RTSTRUCT. ``stillWanted`` (live sessions)
         * says whether the masks are still wanted once the fetch returns: a
         * teammate's answer, or the annotator's own paint, may have arrived
         * meanwhile. Those masks are only
         * shown, never written, since the team's answer is still none.
         * Returns whether masks were loaded.
         */
        async _prefill(stillWanted) {
            // An item starts from its RTSTRUCT or from an integer label map
            // (FreeSurfer, TotalSegmentator, nnU-Net output): whichever of the
            // two configured fields the item fills, the RTSTRUCT first.
            const record = this._record();
            const named = (field) => (field && typeof record[field] === 'string' && record[field])
                ? record[field] : null;
            const rtstruct = named(this.config.prefillField);
            const labelmap = !rtstruct && named(this.config.prefillLabelmapField);
            // Neither file on the item: the scheme's model, when it has one.
            const source = rtstruct ? 'rtstruct' : labelmap ? 'labelmap'
                : this.config.prefillModel ? 'model' : null;
            if (!source) return false;
            const query = new URLSearchParams({volume: this.path, schema: this.config.schema});
            query.set(source, source === 'model' ? '1' : (rtstruct || labelmap));
            const response = await fetch(`/media/volume-tools/prefill?${query}`);
            const body = await response.json().catch(() => ({}));
            if (stillWanted && !stillWanted()) return false;
            const what = source === 'labelmap' ? 'label map'
                : source === 'model' ? 'model\u2019s segmentation' : 'RTSTRUCT';
            if (!response.ok) {
                this._status(body.error || `The ${what} could not be loaded.`, 'error');
                return false;
            }
            this._loadMasks(body.masks || {});
            this.prefilledFrom = source;
            const unmatched = body.unmatched || [];
            const note = !unmatched.length ? '' : source !== 'rtstruct'
                ? ` Not loaded (no label has that value): ${unmatched.join(', ')}.`
                : ` Not loaded (no label of that name): ${unmatched.join(', ')}.`;
            const whose = source === 'model' ? `the ${what}` : `the item's ${what}`;
            this._status(this.readOnly ? `Showing ${whose}.${note}` : `Started from ${whose}.${note}`);
            if (stillWanted) return true;
            // Written but not announced: opening an item is not answering it.
            // The value goes with the next save (Next, or any edit).
            this._hydrating = true;
            try { this._save(); } finally { this._hydrating = false; }
            return true;
        }

        // -- persistence ---------------------------------------------------

        _loadMasks(stored) {
            this._maskVersion++;
            for (const [label, slices] of Object.entries(stored || {})) {
                if (!this.labels.some(l => l.name === label)) continue;
                this.masks[label] = LabelSlices.fromStored(slices, this.nI * this.nJ);
            }
        }

        _hasAnything() {
            return this.shapes.length > 0 || (this.nodes || []).length > 0
                || Object.values(this.masks).some(map => map.any());
        }

        _restoreFromInput() {
            if (!this.input || !this.input.value) return;
            this._hydrating = true;
            try {
                const data = JSON.parse(this.input.value);
                this._loadMasks(data.masks || {});
                this.shapes = Array.isArray(data.shapes) ? data.shapes : [];
                this.nodes = (data.skeleton && Array.isArray(data.skeleton.nodes)) ? data.skeleton.nodes : [];
                this.selectedNode = null;
                this.prefilledFrom = data.prefilled_from || null;
                this._renderShapeList();
            } catch (err) {
                console.warn('[volume] stored annotation could not be read', err);
            } finally {
                this._hydrating = false;
            }
        }

        /**
         * Replace every mask and shape with ``value`` (the stored JSON, or
         * null for none) and redraw. A teammate's answer in a live session
         * arrives this way. Unlike ``_restoreFromInput`` it drops what is
         * here first: masks load label by label, so a label the new answer
         * lacks (or a null answer) would otherwise keep its old paint. It
         * neither writes the input nor fires change, so nothing is saved.
         * The slice, window and tool stay; a stroke or box in progress and
         * the undo history are dropped (undo would revert the teammate).
         * The status line goes, as on a reload of the answer; an empty
         * answer shows what an unanswered item shows, the RTSTRUCT prefill,
         * once it has been fetched. Returns false before the volume has
         * loaded.
         */
        replaceFromValue(value) {
            if (!this.info || !this.nI) return false;
            const replaced = this._replaced = (this._replaced || 0) + 1;
            let data = {};
            if (value) {
                try {
                    data = JSON.parse(value);
                } catch (err) {
                    return false;
                }
                if (!data || typeof data !== 'object' || Array.isArray(data)) return false;
            }
            this._hydrating = true;
            try {
                this.masks = {};
                this._maskVersion++;
                this._loadMasks(data.masks || {});
                this.shapes = Array.isArray(data.shapes) ? data.shapes : [];
                this.nodes = (data.skeleton && Array.isArray(data.skeleton.nodes)) ? data.skeleton.nodes : [];
                this.selectedNode = null;
                this.prefilledFrom = data.prefilled_from || null;
                this.history = [];
                this._painting = null;
                this._box = null;
                this._polygon = null;
            } finally {
                this._hydrating = false;
            }
            this._status('');
            this._renderShapeList();
            this._refreshOverlays();
            if (!this._hasAnything() && (this.config.prefillField || this.config.prefillLabelmapField || this.config.prefillModel)) {
                this._prefill(() => this._replaced === replaced && !this._hasAnything()).then((loaded) => {
                    if (loaded) this._refreshOverlays();
                }).catch(() => { /* no prefill: the cleared answer stays empty */ });
            }
            return true;
        }

        serialize() {
            const masks = {};
            for (const [label, map] of Object.entries(this.masks)) {
                const slices = map.toStored();
                if (Object.keys(slices).length) masks[label] = slices;
            }
            // spacing: the voxel size in mm, so agreement can report
            // distances in millimetres without opening the file.
            const out = {volume: this.path, shape: [this.nI, this.nJ, this.nK],
                         spacing: [this.dI, this.dJ, this.dK],
                         labels: this.labels.map(l => l.name), masks, shapes: this.shapes};
            if (this.prefilledFrom) out.prefilled_from = this.prefilledFrom;
            // Skeleton nodes in canonical voxel (i, j, k), with the voxel
            // spacing the SWC export scales them by.
            if ((this.nodes || []).length) {
                out.skeleton = {nodes: this.nodes, spacing: [this.dI, this.dJ, this.dK]};
            }
            return out;
        }

        _save() {
            this._scheduleNiivue();
            if (!this.input || this.readOnly) return;
            this.input.value = JSON.stringify(this.serialize());
            this.input.setAttribute('data-modified', 'true');
            if (!this._hydrating) {
                this.input.dispatchEvent(new Event('change', {bubbles: true}));
            }
        }
    }

    /**
     * A NIfTI-1 file (uint16, little-endian) for ``data`` in i-fastest order,
     * with ``affine`` (canonical voxel -> RAS mm) as its sform: the 3D view's
     * label overlay, built in the browser from the masks being edited.
     */
    function niftiBytes(data, dims, spacing, affine) {
        const buffer = new ArrayBuffer(352 + data.byteLength);
        const view = new DataView(buffer);
        view.setInt32(0, 348, true);
        [3, dims[0], dims[1], dims[2], 1, 1, 1, 1].forEach((v, n) => view.setInt16(40 + 2 * n, v, true));
        view.setInt16(70, 512, true);             // datatype: uint16
        view.setInt16(72, 16, true);              // bitpix
        [1, spacing[0], spacing[1], spacing[2], 0, 0, 0, 0]
            .forEach((v, n) => view.setFloat32(76 + 4 * n, v, true));
        view.setFloat32(108, 352, true);          // vox_offset
        view.setFloat32(112, 1, true);            // scl_slope
        view.setInt16(254, 1, true);              // sform_code: scanner
        const a = affine || [[spacing[0], 0, 0, 0], [0, spacing[1], 0, 0], [0, 0, spacing[2], 0]];
        for (let r = 0; r < 3; r++) {
            for (let c = 0; c < 4; c++) view.setFloat32(280 + 16 * r + 4 * c, a[r][c], true);
        }
        [0x6e, 0x2b, 0x31, 0].forEach((v, n) => view.setUint8(344 + n, v));   // "n+1\0"
        new Uint16Array(buffer, 352).set(data);
        return buffer;
    }

    /** Why two volumes' grids differ, or '' when one mask fits both. */
    function sameGrid(a, b) {
        if (!a || !b || !Array.isArray(a.shape) || !Array.isArray(b.shape)) return 'no geometry to compare';
        if (a.shape.join('x') !== b.shape.join('x')) {
            return `its grid is ${b.shape.join(' x ')}, the masks' is ${a.shape.join(' x ')}`;
        }
        if (a.affine && b.affine) {
            const corners = [[0, 0, 0], [a.shape[0] - 1, a.shape[1] - 1, a.shape[2] - 1]];
            for (const [i, j, k] of corners) {
                for (let r = 0; r < 3; r++) {
                    const p = a.affine[r][0] * i + a.affine[r][1] * j + a.affine[r][2] * k + a.affine[r][3];
                    const q = b.affine[r][0] * i + b.affine[r][1] * j + b.affine[r][2] * k + b.affine[r][3];
                    if (Math.abs(p - q) > 1e-3) return 'it is positioned differently (another affine)';
                }
            }
        }
        return '';
    }

    /**
     * This page's id nonce. Two members' browsers each numbering their first
     * box 1 must not produce one id, or the server's element-by-element merge
     * of the shared answer keeps one box and drops the other.
     */
    const ID_NONCE = Math.random().toString(36).slice(2, 8) || 'x';
    let idCounter = 0;
    function newShapeId() {
        idCounter += 1;
        return `vol_${ID_NONCE}_${idCounter}`;
    }

    root.VolumeAnnotationManager = VolumeAnnotationManager;
    root.VolumeAnnotationRLE = {encode: rleEncode, decode: rleDecode, LabelSlices};
    root.VolumeAnnotationGrid = {sameGrid};
    root.VolumeAnnotationNifti = {niftiBytes};
    VolumeAnnotationManager.newShapeId = newShapeId;

    // Live collaborative sessions (collab.js): a teammate's saved answer is
    // already in the hidden input; replace this scheme's masks and shapes.
    root.potatoCollabWidgets = root.potatoCollabWidgets || {};
    root.potatoCollabWidgets.volume_annotation = {
        apply(ctx) {
            const box = Array.from(document.querySelectorAll('.volume-annotation-container'))
                .find((el) => el.getAttribute('data-schema') === ctx.schema);
            const manager = box && box.annotationManager;
            if (!manager || typeof manager.replaceFromValue !== 'function') return false;
            return manager.replaceFromValue(ctx.value) === true;
        },
    };
})(typeof window !== 'undefined' ? window : globalThis);
