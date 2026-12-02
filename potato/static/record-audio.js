/**
 * record_audio: record a clip for the item, listen back, record again.
 *
 * The form comes from server_utils/schemas/record_audio.py. A finished take
 * is uploaded to /recordings/api/upload (potato/recordings.py); the answer
 * stored through /updateinstance is the JSON the server returns
 * ({file, duration, mime, takes}). restore() puts a saved clip back after
 * navigation (annotation.js calls it after populateInputValues).
 */
(function () {
    'use strict';

    const MIME_CANDIDATES = ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus',
                             'audio/mp4'];
    const active = new Map();   // schema -> {recorder, stream, chunks, started, timer}

    function settings(form) {
        try { return JSON.parse(form.getAttribute('data-record-settings') || '{}'); }
        catch (e) { return {}; }
    }

    function parts(form) {
        return {
            start: form.querySelector('.record-audio-start'),
            stop: form.querySelector('.record-audio-stop'),
            timer: form.querySelector('.record-audio-timer'),
            audio: form.querySelector('.record-audio-playback'),
            status: form.querySelector('.record-audio-status'),
            input: form.querySelector('.record-audio-input'),
        };
    }

    function clock(seconds) {
        const s = Math.max(0, Math.floor(seconds));
        return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
    }

    function instanceId() {
        if (typeof currentInstance !== 'undefined' && currentInstance && currentInstance.id) {
            return String(currentInstance.id);
        }
        const el = document.getElementById('instance_id');
        return el ? el.value : '';
    }

    function answerOf(input) {
        try { return JSON.parse(input.value || 'null'); } catch (e) { return null; }
    }

    function show(form, answer) {
        const p = parts(form);
        const opts = settings(form);
        if (answer && answer.file) {
            p.audio.src = '/recordings/file/' + answer.file.split('/').map(encodeURIComponent).join('/');
            p.audio.hidden = false;
            p.start.textContent = 'Record again';
            p.start.hidden = opts.allow_rerecord === false;
        } else {
            p.audio.removeAttribute('src');
            p.audio.hidden = true;
            p.start.textContent = 'Record';
            p.start.hidden = false;
        }
    }

    async function start(form) {
        const schema = form.getAttribute('data-schema-name');
        const p = parts(form);
        const opts = settings(form);
        if (active.has(schema)) return;
        if (!navigator.mediaDevices || !window.MediaRecorder) {
            p.status.textContent = 'This browser cannot record audio.';
            return;
        }
        let stream;
        try {
            stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        } catch (err) {
            p.status.textContent = 'Recording needs access to a microphone. Allow it in the browser and try again.';
            return;
        }
        const mime = MIME_CANDIDATES.find(m => MediaRecorder.isTypeSupported(m)) || '';
        const recorder = new MediaRecorder(stream, mime ? { mimeType: mime } : {});
        const state = { recorder, stream, chunks: [], started: performance.now(), timer: null };
        active.set(schema, state);
        recorder.addEventListener('dataavailable', e => { if (e.data && e.data.size) state.chunks.push(e.data); });
        recorder.addEventListener('stop', () => finish(form, state));
        recorder.start();
        p.start.hidden = true;
        p.stop.hidden = false;
        p.stop.focus();
        p.status.textContent = 'Recording…';
        const max = Number(opts.max_seconds) || 60;
        state.timer = setInterval(() => {
            const elapsed = (performance.now() - state.started) / 1000;
            p.timer.textContent = clock(elapsed) + ' / ' + clock(max);
            if (elapsed >= max) stop(form);
        }, 200);
    }

    function stop(form) {
        const schema = form.getAttribute('data-schema-name');
        const state = active.get(schema);
        if (!state || state.recorder.state === 'inactive') return;
        state.duration = (performance.now() - state.started) / 1000;
        clearInterval(state.timer);
        state.recorder.stop();
    }

    async function finish(form, state) {
        const schema = form.getAttribute('data-schema-name');
        const p = parts(form);
        const opts = settings(form);
        active.delete(schema);
        state.stream.getTracks().forEach(t => t.stop());
        p.stop.hidden = true;
        p.start.hidden = false;
        const duration = Math.min(state.duration || 0, Number(opts.max_seconds) || 60);
        if (opts.min_seconds && duration < opts.min_seconds) {
            p.status.textContent = `That recording is shorter than ${opts.min_seconds} seconds. Record it again.`;
            return;
        }
        const type = state.recorder.mimeType || (state.chunks[0] && state.chunks[0].type) || 'audio/webm';
        const blob = new Blob(state.chunks, { type });
        const previous = answerOf(p.input);
        const body = new FormData();
        body.append('instance_id', instanceId());
        body.append('schema', schema);
        body.append('duration', duration.toFixed(2));
        body.append('takes', String(((previous && previous.takes) || 0) + 1));
        body.append('audio', blob, 'take');
        p.status.textContent = 'Saving the recording…';
        let answer;
        try {
            const response = await fetch('/recordings/api/upload', {
                method: 'POST', body, credentials: 'same-origin' });
            answer = await response.json().catch(() => ({}));
            if (!response.ok) {
                p.status.textContent = answer.error || 'The recording could not be saved.';
                return;
            }
        } catch (err) {
            p.status.textContent = 'The recording could not be saved. Check the connection and record again.';
            return;
        }
        const value = { file: answer.file, duration: answer.duration, mime: answer.mime,
                        takes: answer.takes };
        p.input.value = JSON.stringify(value);
        p.input.setAttribute('data-modified', 'true');
        p.input.dispatchEvent(new Event('change', { bubbles: true }));
        show(form, value);
        p.timer.textContent = clock(duration) + ' / ' + clock(Number(opts.max_seconds) || 60);
        p.status.textContent = `Recorded ${duration.toFixed(1)} seconds.`;
    }

    /** Put each scheme's saved clip back on the page. */
    function restore() {
        document.querySelectorAll('.annotation-form.record-audio').forEach(form => {
            const schema = form.getAttribute('data-schema-name');
            const p = parts(form);
            const saved = (typeof currentAnnotations !== 'undefined' && currentAnnotations
                           && currentAnnotations[schema]) ? currentAnnotations[schema].recording : null;
            if (saved) {
                p.input.value = typeof saved === 'string' ? saved : JSON.stringify(saved);
                p.input.setAttribute('data-server-set', 'true');
            }
            const answer = answerOf(p.input);
            show(form, answer);
            p.status.textContent = answer && answer.file
                ? `Recorded ${Number(answer.duration || 0).toFixed(1)} seconds.` : '';
        });
    }

    document.addEventListener('click', event => {
        const button = event.target.closest && event.target.closest('.record-audio-btn');
        if (!button) return;
        const form = button.closest('.annotation-form.record-audio');
        if (!form) return;
        if (button.classList.contains('record-audio-start')) start(form);
        else stop(form);
    });
    document.addEventListener('DOMContentLoaded', restore);

    window.RecordAudio = { restore };
})();
