/**
 * Segment proposals for audio (segment_proposals;
 * potato/ai/segment_proposals.py).
 *
 * Draws the speech the server found as grey "proposed" segments on the
 * waveform, outside the annotation: they are never saved as they are. Clicking
 * one, or Add in the list below the waveform, turns it into a real segment
 * with the active label, to adjust as usual. Add all accepts the rest.
 *
 * window.POTATO_SEGMENT_PROPOSALS = {schemes: [...]}
 */
(function () {
    'use strict';

    const cfg = window.POTATO_SEGMENT_PROPOSALS;
    if (!cfg || !Array.isArray(cfg.schemes) || !cfg.schemes.length || window.potatoSegmentProposals) return;

    const GHOST = 'proposed_';
    const done = new WeakSet();

    function fmt(seconds) {
        const m = Math.floor(seconds / 60);
        const s = (seconds - m * 60).toFixed(1).padStart(4, '0');
        return `${m}:${s}`;
    }

    function panelFor(container) {
        let panel = container.querySelector('.segment-proposals');
        if (!panel) {
            panel = document.createElement('div');
            panel.className = 'segment-proposals';
            panel.setAttribute('aria-label', 'Proposed speech segments');
            container.appendChild(panel);
        }
        return panel;
    }

    function accept(manager, proposal) {
        try { manager.peaks.segments.removeById(GHOST + proposal.n); } catch (err) { /* already gone */ }
        manager.createSegment(proposal.start, proposal.end);
        proposal.accepted = true;
    }

    function render(container, manager, proposals) {
        const panel = panelFor(container);
        panel.replaceChildren();
        const open = proposals.filter(p => !p.accepted);
        if (!open.length) { panel.remove(); return; }
        const head = document.createElement('p');
        head.className = 'segment-proposals-head';
        head.textContent = `${open.length} proposed speech ${open.length === 1 ? 'segment' : 'segments'} `
            + '(grey on the waveform). Add one, or click it on the waveform; each takes the selected label.';
        const all = document.createElement('button');
        all.type = 'button';
        all.className = 'btn btn-sm btn-outline-secondary';
        all.textContent = 'Add all';
        all.addEventListener('click', () => { open.forEach(p => accept(manager, p)); render(container, manager, proposals); });
        head.append(' ', all);
        panel.appendChild(head);
        const list = document.createElement('ul');
        list.className = 'segment-proposals-list';
        for (const p of open) {
            const li = document.createElement('li');
            const label = document.createElement('span');
            label.textContent = `${fmt(p.start)}–${fmt(p.end)}` + (p.speaker ? ` · ${p.speaker}` : '');
            const add = document.createElement('button');
            add.type = 'button';
            add.className = 'btn btn-sm btn-link';
            add.textContent = 'Add';
            add.setAttribute('aria-label', `Add the segment from ${fmt(p.start)} to ${fmt(p.end)}`);
            add.addEventListener('click', () => { accept(manager, p); render(container, manager, proposals); });
            li.append(label, ' ', add);
            list.appendChild(li);
        }
        panel.appendChild(list);
    }

    async function load(container) {
        const manager = container.audioAnnotationManager;
        const schema = container.dataset.schema;
        if (!manager || !manager.peaks || done.has(manager) || !cfg.schemes.includes(schema)) return;
        done.add(manager);
        let data;
        try {
            const response = await fetch(`/api/segment_proposals?schema=${encodeURIComponent(schema)}`,
                                         {credentials: 'same-origin'});
            if (!response.ok) return;
            data = await response.json();
        } catch (err) {
            return;
        }
        // A proposal that overlaps a segment already drawn is not offered.
        const drawn = (manager.segments || []).map(s => [s.startTime, s.endTime]);
        const proposals = (data.segments || [])
            .filter(seg => !drawn.some(([a, b]) => seg.start < b && seg.end > a))
            .map((seg, n) => ({...seg, n, accepted: false}));
        if (!proposals.length) return;
        for (const p of proposals) {
            manager.peaks.segments.add({id: GHOST + p.n, startTime: p.start, endTime: p.end,
                                        labelText: 'proposed', color: 'rgba(120,120,120,0.35)',
                                        editable: false});
        }
        // The manager registered its own (bound) click handler with Peaks;
        // this one runs beside it. Whichever runs last, the segment just
        // added ends up selected rather than the removed proposal.
        manager.peaks.on('segments.click', (event) => {
            const id = event && event.segment && String(event.segment.id);
            if (!id || !id.startsWith(GHOST)) return;
            const p = proposals.find(x => GHOST + x.n === id);
            if (!p || p.accepted) return;
            accept(manager, p);
            render(container, manager, proposals);
            const added = manager.segments[manager.segments.length - 1];
            if (added) setTimeout(() => manager.selectSegment(added.id), 0);
        });
        render(container, manager, proposals);
    }

    function scanSoon() {
        let tries = 0;
        const timer = setInterval(() => {
            document.querySelectorAll('.audio-annotation-container[data-schema]').forEach(load);
            if (++tries > 40) clearInterval(timer);
        }, 250);
    }
    document.addEventListener('potato:instance-ready', scanSoon);
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', scanSoon);
    else scanSoon();

    window.potatoSegmentProposals = {load};

    const style = document.createElement('style');
    style.textContent = `
.segment-proposals { margin: var(--space-sm, .5rem) 0 0; font-size: var(--text-dense, .875rem); }
.segment-proposals-head { margin: 0 0 var(--space-xs, .25rem); }
.segment-proposals-list { list-style: none; padding: 0; margin: 0; display: flex; flex-wrap: wrap;
  gap: var(--space-xs, .25rem) var(--space-md, 1rem); font-variant-numeric: tabular-nums; }
`;
    document.head.appendChild(style);
})();
