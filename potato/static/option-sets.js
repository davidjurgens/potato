/**
 * Conformal option sets (decision_assist.option_sets).
 *
 * Outlines the options of a radio or select scheme that hold the answer with
 * the study's stated probability (potato/ai/option_sets.py). Nothing is
 * dimmed and the order does not change. With `show: after_answer` (the
 * default) the set is asked for once the annotator's answer is saved, and the
 * server sends nothing before that.
 *
 * window.POTATO_OPTION_SETS = {schemes: [...], show: "after_answer"|"before"}
 */
(function () {
    'use strict';

    const cfg = window.POTATO_OPTION_SETS;
    if (!cfg || !Array.isArray(cfg.schemes) || !cfg.schemes.length || window.potatoOptionSets) return;

    function form(scheme) {
        return document.querySelector(`form[data-schema-name="${CSS.escape(scheme)}"]`);
    }

    function clear(box) {
        box.querySelectorAll('.option-set-member').forEach(el => el.classList.remove('option-set-member'));
        box.querySelectorAll('.option-set-note').forEach(el => el.remove());
    }

    function apply(scheme, options, coverage) {
        const box = form(scheme);
        if (!box) return;
        clear(box);
        if (!options || !options.length) return;
        const wanted = new Set(options.map(String));
        box.querySelectorAll('input[type="radio"]').forEach(input => {
            if (!wanted.has(input.value)) return;
            const option = input.closest('.shadcn-radio-option') || input.parentElement;
            if (option) option.classList.add('option-set-member');
        });
        const note = document.createElement('p');
        note.className = 'option-set-note';
        note.setAttribute('role', 'note');
        const share = Math.round((coverage || 0.9) * 100);
        const select = box.querySelector('select');
        if (select) {
            // A native dropdown cannot outline its options: name them instead.
            const names = Array.from(select.options).filter(o => wanted.has(o.value)).map(o => o.textContent.trim());
            note.textContent = `The answer is among these about ${share}% of the time: ${names.join(', ')}.`;
        } else {
            note.textContent = `The outlined options hold the answer about ${share}% of the time.`;
        }
        (box.querySelector('fieldset') || box).appendChild(note);
    }

    async function load(scheme) {
        try {
            const response = await fetch(`/api/option_sets?scheme=${encodeURIComponent(scheme)}`,
                                         {credentials: 'same-origin'});
            if (!response.ok) return;
            const data = await response.json();
            apply(scheme, data.options, data.coverage);
        } catch (err) {
            /* no set: the page is unchanged */
        }
    }

    const event = cfg.show === 'before' ? 'potato:instance-ready' : 'potato:annotations-saved';
    document.addEventListener(event, () => cfg.schemes.forEach(load));
    window.potatoOptionSets = {load, apply};

    const style = document.createElement('style');
    style.textContent = `
.option-set-member {
  outline: 2px solid var(--primary, #4f46e5);
  outline-offset: 2px;
  border-radius: var(--radius, 6px);
}
.option-set-note { margin: var(--space-sm, .5rem) 0 0; font-size: var(--text-dense, .875rem);
  color: var(--muted-foreground, #555); }
`;
    document.head.appendChild(style);
})();
