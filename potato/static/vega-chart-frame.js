/*
 * vega_chart frame: draws one Vega-Lite or Vega specification inside
 * /vega_chart/frame. The frame is sandboxed to "allow-scripts" (an opaque
 * origin) and its Content-Security-Policy allows no connections, so the
 * specification can neither reach the page nor the network.
 *
 * Messages:
 *   page -> frame: {source: 'potato-vega-chart', type: 'draw', spec, kind,
 *                   renderer, texts}
 *   frame -> page: {source: 'potato-vega-chart', type: 'ready'} on load,
 *                  {type: 'drawn', height, warnings: [...]},
 *                  {type: 'error', message}
 * The page's origin is not known here (the frame's own is opaque), so
 * messages go to '*'; they carry only what the page sent and the chart's
 * size. The page checks that a message comes from this frame's window.
 */
(function () {
    'use strict';

    var SOURCE = 'potato-vega-chart';
    var chart = document.getElementById('vc-chart');
    var message = document.getElementById('vc-message');
    var view = null;
    var drawn = false;

    function send(msg) {
        if (window.parent && window.parent !== window) {
            window.parent.postMessage(Object.assign({source: SOURCE}, msg), '*');
        }
    }

    function height() {
        return Math.ceil(Math.max(document.documentElement.scrollHeight, document.body.scrollHeight));
    }

    /* A loader that loads nothing: data must be inside the specification.
       The policy would block the request anyway; this gives the reason. */
    function noNetwork(texts) {
        var loader = window.vega.loader();
        loader.load = function (uri) {
            return Promise.reject(new Error((texts.url_data || 'Data from a URL is not loaded:') + ' ' + uri));
        };
        loader.sanitize = function (uri) {
            return Promise.reject(new Error((texts.url_data || 'Data from a URL is not loaded:') + ' ' + uri));
        };
        return loader;
    }

    function draw(msg) {
        if (drawn) { return; }   // one specification per frame
        drawn = true;
        var texts = msg.texts || {};
        var warnings = [];
        var logger = {
            level: function () { return logger; },
            error: function () { warnings.push(Array.prototype.join.call(arguments, ' ')); return logger; },
            warn: function () { warnings.push(Array.prototype.join.call(arguments, ' ')); return logger; },
            info: function () { return logger; },
            debug: function () { return logger; }
        };
        try {
            var spec = msg.spec;
            if (msg.kind !== 'vega') {
                spec = window.vegaLite.compile(spec, {logger: logger}).spec;
            }
            view = new window.vega.View(window.vega.parse(spec), {
                renderer: msg.renderer === 'canvas' ? 'canvas' : 'svg',
                container: chart,
                hover: true,
                loader: noNetwork(texts),
                logger: logger
            });
            view.runAsync().then(function () {
                send({type: 'drawn', height: height(), warnings: warnings.slice(0, 5)});
            }).catch(function (e) {
                fail(e);
            });
        } catch (e) {
            fail(e);
        }
    }

    function fail(e) {
        var text = String(e && e.message || e).slice(0, 400);
        message.textContent = text;
        send({type: 'error', message: text, height: height()});
    }

    window.addEventListener('message', function (e) {
        // Only the page that holds this frame can send it a specification.
        if (e.source !== window.parent) { return; }
        var msg = e.data;
        if (!msg || msg.source !== SOURCE || msg.type !== 'draw') { return; }
        draw(msg);
    });

    if (!window.vega || !window.vegaLite) {
        fail(new Error('vega did not load'));
        return;
    }
    send({type: 'ready'});
})();
