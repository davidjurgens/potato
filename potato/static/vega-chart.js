/*
 * vega_chart display: loads /vega_chart/frame into each chart's sandboxed
 * iframe, sends it the specification once the frame says it is ready, and
 * sizes the iframe to the drawn chart.
 *
 * The frame runs with an opaque origin, so messages to it go to '*'. Messages
 * from it are accepted only when they come from that iframe's own window.
 */
(function () {
    'use strict';

    var SOURCE = 'potato-vega-chart';

    function withPrefix(url) {
        return window.potatoUrl ? window.potatoUrl(url) : url;
    }

    function Chart(root) {
        this.root = root;
        this.cfg = {};
        try { this.cfg = JSON.parse(root.getAttribute('data-vc-config') || '{}'); } catch (e) { this.cfg = {}; }
        this.t = this.cfg.texts || {};
        this.frame = root.querySelector('.vc-frame');
        this.status = root.querySelector('.vc-status');
        this.spec = null;
        try { this.spec = JSON.parse(root.getAttribute('data-vc-spec') || 'null'); } catch (e) { this.spec = null; }
    }

    Chart.prototype.say = function (text, alert) {
        if (!this.status) { return; }
        this.status.textContent = text || '';
        if (alert) { this.status.setAttribute('role', 'alert'); }
    };

    Chart.prototype.onMessage = function (e) {
        if (!this.frame || e.source !== this.frame.contentWindow) { return; }
        var msg = e.data;
        if (!msg || msg.source !== SOURCE) { return; }
        if (msg.type === 'ready') {
            this.frame.contentWindow.postMessage({
                source: SOURCE, type: 'draw', spec: this.spec, kind: this.cfg.kind,
                renderer: this.cfg.renderer, texts: this.t
            }, '*');
        } else if (msg.type === 'drawn' || msg.type === 'error') {
            this.root.setAttribute('data-vc-state', msg.type);
            var h = Math.max(80, Math.min(this.cfg.maxHeight || 900, Number(msg.height) || 0));
            if (h) { this.frame.style.height = (h + 4) + 'px'; }
            if (msg.type === 'error') {
                this.say((this.t.failed || 'The chart could not be drawn:') + ' ' + String(msg.message || ''), true);
                this.root.classList.add('vc-has-error');
            } else if (this.warnings(msg.warnings).length) {
                this.say((this.t.warnings || 'Drawn, with warnings:') + ' ' + this.warnings(msg.warnings).join('; '));
            } else {
                this.say('');
            }
        }
    };

    /* Vega's warnings, less the data-URL ones: the note under the chart
       already names those URLs, and the empty scales they leave behind
       ("Infinite extent") follow from them. */
    Chart.prototype.warnings = function (list) {
        var hasNote = !!this.root.querySelector('.vc-note');
        return (Array.isArray(list) ? list : []).map(String).filter(function (w) {
            return !(hasNote && /Loading failed|Infinite extent/.test(w));
        });
    };

    Chart.prototype.init = function () {
        var self = this;
        if (!this.frame) { return; }
        window.addEventListener('message', function (e) { self.onMessage(e); });
        this.frame.src = withPrefix(this.frame.getAttribute('data-src') || '/vega_chart/frame');
    };

    function boot() {
        document.querySelectorAll('.vega-chart-display').forEach(function (root) {
            if (root._vcChart || !root.querySelector('.vc-frame')) { return; }
            try {
                root._vcChart = new Chart(root);
                root._vcChart.init();
            } catch (e) {
                console.error('[vega_chart] failed to start', e);
            }
        });
    }

    window.PotatoVegaChart = {boot: boot};
    if (typeof document !== 'undefined') {
        if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', boot); }
        else { boot(); }
    }
})();
