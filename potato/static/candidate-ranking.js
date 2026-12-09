/**
 * Candidate ranking (decision_assist.candidate_ranking).
 *
 * window.potatoRankCandidates(kind, anchor, candidates, span) asks the server
 * for the decision model's order of a list of candidates
 * (potato/ai/candidate_ranking.py) and resolves to the candidate ids in that
 * order, or null when ranking is off or fails, in which case callers keep the
 * order they had. `kind` is coreference, entity or ontology; `candidates` is
 * [{id, text, start?, end?}] (offsets for coreference mentions); `span` is
 * {start, end} of the mention in the item text; `scheme` names an ontology
 * picker's scheme. The server checks these against saved spans and the
 * scheme's ontology.
 *
 * window.POTATO_CANDIDATE_RANKING = {kinds: [...], chips: 3}
 */
(function () {
    'use strict';

    const cfg = window.POTATO_CANDIDATE_RANKING;
    if (!cfg || !Array.isArray(cfg.kinds) || window.potatoRankCandidates) return;

    function currentId() {
        try {
            // eslint-disable-next-line no-undef
            return (typeof currentInstance !== 'undefined' && currentInstance) ? currentInstance.id : null;
        } catch (err) {
            return null;
        }
    }

    async function rankCandidates(kind, anchor, candidates, span, scheme) {
        const id = currentId();
        if (!id || !cfg.kinds.includes(kind) || !Array.isArray(candidates) || candidates.length < 2) {
            return null;
        }
        try {
            const response = await fetch('/api/rank_candidates', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                credentials: 'same-origin',
                body: JSON.stringify({
                    instance_id: id, kind, anchor: anchor || '',
                    start: span ? span.start : null, end: span ? span.end : null,
                    scheme: scheme || '',
                    candidates: candidates.map(c => ({
                        id: String(c.id), text: String(c.text || ''),
                        start: Number.isInteger(c.start) ? c.start : null,
                        end: Number.isInteger(c.end) ? c.end : null,
                    })),
                }),
            });
            if (!response.ok) return null;
            const data = await response.json();
            return Array.isArray(data.order) && data.order.length ? data.order.map(String) : null;
        } catch (err) {
            return null;
        }
    }

    /** Reorder `items` by `order` (ids from idOf); unranked items keep their place after. */
    function reorder(items, order, idOf) {
        if (!order) return items;
        const rank = new Map(order.map((id, i) => [id, i]));
        return items.map((item, i) => [item, rank.has(idOf(item)) ? rank.get(idOf(item)) : order.length + i])
            .sort((a, b) => a[1] - b[1]).map(pair => pair[0]);
    }

    window.potatoRankCandidates = rankCandidates;
    window.potatoRankCandidates.reorder = reorder;
    window.potatoRankCandidates.chips = cfg.chips || 3;
})();
