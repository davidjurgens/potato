/**
 * Region label suggestions (region_labels; potato/ai/region_label.py).
 *
 * After the annotator draws a shape and it is saved, the server's calibrated
 * region classifier looks at its crop (one check per saved shape). When it is confident the shape is something other than
 * the label drawn, a chip offers that label: Use relabels the shape, Dismiss
 * leaves it. Nothing is shown otherwise, and nothing is relabelled without a
 * click.
 *
 * window.POTATO_REGION_LABELS = {schemes: [...]}
 */
(function () {
    'use strict';

    const cfg = window.POTATO_REGION_LABELS;
    if (!cfg || !Array.isArray(cfg.schemes) || !cfg.schemes.length || window.potatoRegionLabels) return;

    const watched = new WeakSet();

    function currentId() {
        try {
            // eslint-disable-next-line no-undef
            return (typeof currentInstance !== 'undefined' && currentInstance) ? currentInstance.id : null;
        } catch (err) {
            return null;
        }
    }

    function removeChip(container) {
        container.querySelectorAll('.region-label-chip').forEach(c => c.remove());
    }

    function showChip(container, manager, index, result) {
        removeChip(container);
        const chip = document.createElement('div');
        chip.className = 'region-label-chip';
        chip.setAttribute('role', 'status');
        const text = document.createElement('span');
        text.textContent = `This shape looks like "${result.label}" (${Math.round(result.p * 100)}%).`;
        const use = document.createElement('button');
        use.type = 'button';
        use.className = 'btn btn-sm btn-outline-primary';
        use.textContent = `Use "${result.label}"`;
        use.addEventListener('click', () => {
            if (typeof manager.relabelAnnotation === 'function') manager.relabelAnnotation(index, result.label);
            removeChip(container);
        });
        const dismiss = document.createElement('button');
        dismiss.type = 'button';
        dismiss.className = 'btn btn-sm btn-link';
        dismiss.textContent = 'Dismiss';
        dismiss.addEventListener('click', () => removeChip(container));
        chip.append(text, ' ', use, ' ', dismiss);
        container.appendChild(chip);
    }

    function watch(container) {
        const manager = container.annotationManager;
        const schema = container.dataset.schema;
        if (!manager || watched.has(manager) || !cfg.schemes.includes(schema)) return;
        watched.add(manager);
        let lastCount = typeof manager.getAnnotationCount === 'function' ? manager.getAnnotationCount() : 0;
        let pending = null;           // a shape drawn but not saved yet

        async function ask(index, object) {
            const id = currentId();
            try {
                const response = await fetch('/api/region_label', {
                    method: 'POST', headers: {'Content-Type': 'application/json'},
                    credentials: 'same-origin',
                    body: JSON.stringify({instance_id: id, schema, object_id: object.id}),
                });
                if (!response.ok) return;
                const result = await response.json();
                if (result && result.pending) {
                    // The server checks saved drawings only: ask again after the save.
                    pending = {index, object};
                    return;
                }
                pending = null;
                if (result && result.label && currentId() === id) showChip(container, manager, index, result);
            } catch (err) {
                /* no suggestion */
            }
        }

        manager.addAnnotationChangeListener((count) => {
            const grew = count > lastCount;
            lastCount = count;
            if (!grew || manager._hydrating) return;
            // The manager serializes to the JSON string it saves.
            let objects = [];
            try {
                const raw = manager._serializeAnnotations();
                objects = typeof raw === 'string' ? JSON.parse(raw || '[]') : (raw || []);
            } catch (err) { return; }
            if (!Array.isArray(objects)) return;
            const index = objects.length - 1;
            const object = objects[index];
            if (object && object.id) ask(index, object);
        });
        document.addEventListener('potato:annotations-saved', () => {
            if (pending) { const p = pending; pending = null; ask(p.index, p.object); }
        });
        document.addEventListener('potato:instance-ready', () => { pending = null; });
    }

    function scan() {
        document.querySelectorAll('.image-annotation-container[data-schema]').forEach(watch);
    }

    // Managers are built after the image loads: look again for a few seconds.
    function scanSoon() {
        let tries = 0;
        const timer = setInterval(() => {
            scan();
            if (++tries > 20) clearInterval(timer);
        }, 250);
    }
    document.addEventListener('potato:instance-ready', scanSoon);
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', scanSoon);
    else scanSoon();

    window.potatoRegionLabels = {scan};

    const style = document.createElement('style');
    style.textContent = `
.region-label-chip { margin: var(--space-sm, .5rem) 0 0; padding: var(--space-xs, .25rem) var(--space-sm, .5rem);
  border: 1px solid var(--border, #ddd); border-radius: var(--radius, 6px); background: var(--muted, #f4f4f5);
  font-size: var(--text-dense, .875rem); display: flex; flex-wrap: wrap; gap: var(--space-xs, .25rem);
  align-items: center; }
`;
    document.head.appendChild(style);
})();
