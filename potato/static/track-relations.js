/**
 * Relations between two tracked objects in a video (scene graphs).
 *
 * Attached by the video_annotation generator when a tracking scheme declares
 * `relations` (server_utils/schemas/track_relations.py). The panel picks a
 * subject track, a relation and an object track, and a frame range that
 * defaults to the current frame; "Now" sets either end to the frame on
 * screen. Relations live on the manager (manager.relations) and are saved
 * with the scheme's answer.
 */
(function () {
    'use strict';

    function el(tag, attrs, text) {
        const node = document.createElement(tag);
        Object.entries(attrs || {}).forEach(([k, v]) => node.setAttribute(k, v));
        if (text !== undefined) node.textContent = text;
        return node;
    }

    let counter = 0;
    function newId() {
        counter += 1;
        return `rel_${Math.random().toString(36).slice(2, 8)}_${Date.now().toString(36)}_${counter}`;
    }

    class TrackRelationsPanel {
        constructor(manager, container, relations) {
            this.manager = manager;
            this.defs = relations;
            this.root = el('section', { class: 'track-relations', 'aria-label': 'Relations between tracks' });
            const id = (container.id || 'video') + '-rel';
            this.root.innerHTML = '';
            const title = el('h4', { class: 'track-relations-title' }, 'Relations between tracks');
            const row = el('div', { class: 'track-relations-form' });
            this.subject = el('select', { id: id + '-subject', 'aria-label': 'Subject track' });
            this.predicate = el('select', { id: id + '-predicate', 'aria-label': 'Relation' });
            this.object = el('select', { id: id + '-object', 'aria-label': 'Object track' });
            this.start = el('input', { type: 'number', min: '0', step: '1', id: id + '-start',
                                       'aria-label': 'From frame' });
            this.end = el('input', { type: 'number', min: '0', step: '1', id: id + '-end',
                                     'aria-label': 'To frame' });
            const nowStart = el('button', { type: 'button', class: 'track-relations-now' }, 'Now');
            const nowEnd = el('button', { type: 'button', class: 'track-relations-now' }, 'Now');
            this.add = el('button', { type: 'button', class: 'track-relations-add' }, 'Add relation');
            this.message = el('p', { class: 'track-relations-message', role: 'status', 'aria-live': 'polite' });
            this.list = el('ul', { class: 'track-relations-list' });
            this.defs.forEach(d => this.predicate.appendChild(el('option', { value: d.name }, d.name)));
            const field = (label, ...nodes) => {
                const wrap = el('label', { class: 'track-relations-field' });
                wrap.appendChild(el('span', {}, label));
                nodes.forEach(n => wrap.appendChild(n));
                return wrap;
            };
            row.append(field('Subject', this.subject), field('Relation', this.predicate),
                       field('Object', this.object), field('From frame', this.start, nowStart),
                       field('To frame', this.end, nowEnd), this.add);
            this.root.append(title, row, this.message, this.list);
            container.appendChild(this.root);

            nowStart.addEventListener('click', () => { this.start.value = this.manager.getCurrentFrame(); });
            nowEnd.addEventListener('click', () => { this.end.value = this.manager.getCurrentFrame(); });
            this.add.addEventListener('click', () => this.addRelation());
            // The track list changes as the annotator draws: refresh the
            // choices whenever the panel is used.
            this.root.addEventListener('pointerenter', () => this.refreshTracks());
            this.root.addEventListener('focusin', () => this.refreshTracks());
            this.predicate.addEventListener('change', () => this.refreshTracks());
            this.render();
        }

        /** Rebuild the lists from scratch, e.g. after the item's answer loads. */
        reset() {
            this._signature = null;
            this.refreshTracks();
        }

        tracks() {
            const tm = this.manager.trackingManager;
            return (tm && tm.getTrackingData()) || this.manager.loadedTracks || {};
        }

        /** "grasper 2": a track's label and its place among tracks with that label. */
        trackName(id) {
            const tracks = this.tracks();
            const track = tracks[id];
            if (!track) return '(deleted track)';
            const same = Object.keys(tracks).filter(k => tracks[k].label === track.label);
            return `${track.label} ${same.indexOf(id) + 1}`;
        }

        refreshTracks() {
            const def = this.defs.find(d => d.name === this.predicate.value) || {};
            const tracks = this.tracks();
            // Rebuild only when the tracks or the relation changed: replacing
            // the options while a list is open drops the one being picked.
            const signature = this.predicate.value + '|' + Object.keys(tracks)
                .map(id => id + ':' + tracks[id].label).join(',');
            if (signature === this._signature) return;
            this._signature = signature;
            const fill = (select, allowed) => {
                const keep = select.value;
                const options = Object.keys(tracks)
                    .filter(id => !allowed || allowed.includes(tracks[id].label))
                    .map(id => el('option', { value: id }, this.trackName(id)));
                select.replaceChildren(el('option', { value: '' }, '—'), ...options);
                if (options.some(o => o.value === keep)) select.value = keep;
            };
            fill(this.subject, def.subject_labels);
            fill(this.object, def.object_labels);
            this._defaultFrames();
        }

        _defaultFrames() {
            if (this.start.value === '') this.start.value = this.manager.getCurrentFrame();
            if (this.end.value === '') this.end.value = this.manager.getCurrentFrame();
        }

        addRelation() {
            this.refreshTracks();
            this._defaultFrames();
            const start = parseInt(this.start.value, 10);
            const end = parseInt(this.end.value, 10);
            const problem = !this.subject.value || !this.object.value ? 'Choose a subject and an object track.'
                : this.subject.value === this.object.value ? 'A relation joins two different tracks.'
                : !(Number.isInteger(start) && Number.isInteger(end) && start >= 0 && end >= start)
                    ? 'The range needs a start frame no later than its end frame.' : '';
            if (problem) {
                this.message.textContent = problem;
                return;
            }
            this.manager.relations = this.manager.relations || [];
            this.manager.relations.push({
                id: newId(), subject: this.subject.value, predicate: this.predicate.value,
                object: this.object.value, start_frame: start, end_frame: end,
            });
            this.message.textContent = '';
            this.render();
            this.manager._saveData();
        }

        render() {
            const items = (this.manager.relations || []).map((rel, index) => {
                const li = el('li', { class: 'track-relations-item' });
                const go = el('button', { type: 'button', class: 'track-relations-go' },
                    `${this.trackName(rel.subject)} ${rel.predicate} ${this.trackName(rel.object)}`
                    + `, frames ${rel.start_frame}–${rel.end_frame}`);
                go.addEventListener('click', () => this.manager.seekToFrame(rel.start_frame));
                const remove = el('button', { type: 'button', class: 'track-relations-remove',
                                              'aria-label': 'Remove relation' }, '×');
                remove.addEventListener('click', () => {
                    this.manager.relations.splice(index, 1);
                    this.render();
                    this.manager._saveData();
                });
                li.append(go, remove);
                return li;
            });
            this.list.replaceChildren(...items);
        }
    }

    window.TrackRelations = {
        attach(manager, container, relations) {
            if (manager.relationsPanel) return manager.relationsPanel;
            manager.relations = manager.relations || [];
            manager.relationsPanel = new TrackRelationsPanel(manager, container, relations);
            return manager.relationsPanel;
        },
    };
})();
