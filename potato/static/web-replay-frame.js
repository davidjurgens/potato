/*
 * web_replay frame: runs rrweb-player inside /web_replay/frame, a page with a
 * Content-Security-Policy that keeps the recording's resources (and anything
 * else) from loading off this server. rrweb rebuilds the recorded page in
 * an iframe sandboxed to "allow-same-origin" (no scripts), which inherits
 * that policy.
 *
 * Messages, all same-origin and only from the parent page:
 *   parent -> frame: {type: 'load', events}, {type: 'seek', t, play?},
 *                    {type: 'play'}, {type: 'pause'}
 *   frame -> parent: {type: 'ready', total}, {type: 'time', t},
 *                    {type: 'state', playing}, {type: 'error', message}
 */
(function () {
    'use strict';

    var CONTROLLER = 80;          // rrweb-player's control bar, in pixels
    var player = null;
    var root = document.getElementById('wr-player');

    function send(msg) {
        if (window.parent && window.parent !== window) {
            window.parent.postMessage(Object.assign({source: 'potato-web-replay'}, msg), window.location.origin);
        }
    }

    function size() {
        return {width: Math.max(240, window.innerWidth), height: Math.max(120, window.innerHeight - CONTROLLER)};
    }

    function load(events) {
        if (!Array.isArray(events) || events.length < 2 || typeof window.rrwebPlayer !== 'function') {
            send({type: 'error', message: 'no recording'});
            return;
        }
        root.textContent = '';
        var s = size();
        try {
            player = new window.rrwebPlayer({
                target: root,
                props: {
                    events: events,
                    width: s.width,
                    height: s.height,
                    autoPlay: false,
                    showController: true,
                    skipInactive: false,
                    // Never true: it would let the recording's scripts run.
                    UNSAFE_replayCanvas: false,
                    mouseTail: true,
                },
            });
        } catch (e) {
            send({type: 'error', message: String(e && e.message || e)});
            return;
        }
        player.addEventListener('ui-update-current-time', function (p) {
            send({type: 'time', t: p && p.payload});
        });
        player.addEventListener('ui-update-player-state', function (p) {
            send({type: 'state', playing: p && p.payload === 'playing'});
        });
        var meta = player.getMetaData();
        send({type: 'ready', total: meta ? meta.totalTime : 0});
    }

    window.addEventListener('message', function (ev) {
        if (ev.origin !== window.location.origin || ev.source !== window.parent) { return; }
        var d = ev.data;
        if (!d || typeof d !== 'object' || d.source !== 'potato-web-replay') { return; }
        if (d.type === 'load') { load(d.events); return; }
        if (!player) { return; }
        if (d.type === 'seek' && typeof d.t === 'number' && isFinite(d.t)) {
            var meta = player.getMetaData();
            var end = meta && meta.totalTime ? meta.totalTime : 0;
            player.goto(Math.min(Math.max(0, d.t), end || Math.max(0, d.t)), !!d.play);
        }
        else if (d.type === 'play') { player.play(); }
        else if (d.type === 'pause') { player.pause(); }
    });

    window.addEventListener('resize', function () {
        if (!player) { return; }
        var s = size();
        try { player.$set({width: s.width, height: s.height}); player.triggerResize(); } catch (e) { /* keep the old size */ }
    });

    send({type: 'hello'});
})();
