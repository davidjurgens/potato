/**
 * Point-cloud sequences: keyframed 3D tracks across frames.
 *
 * A sequence item's cloud field holds a list of cloud paths, one per frame.
 * The stored annotation is the same flat list a single cloud stores, each
 * object with `frame` (0-based) and `track_id`. Only keyframes are stored;
 * between two keyframes of a track the object is interpolated (centre, size
 * and point position linearly, rotation by quaternion slerp), and outside its
 * first and last keyframe the track is absent. The server applies the same
 * rule in potato/export/spatial_sequences.py.
 *
 * The viewer keeps `annotations` as the current frame's VIEW, so selection,
 * meshes and the slab panels are unchanged. This module builds that view from
 * the store and merges it back. Free of three.js so Jest can test it.
 */
(function (root) {
    'use strict';

    /** The frame paths in a cloud field, or null for a single cloud. */
    function framesOf(value) {
        if (value && !Array.isArray(value) && typeof value === 'object') value = value.frames;
        if (Array.isArray(value) && value.length
                && value.every((v) => typeof v === 'string')) {
            return value.map((v) => v.trim());
        }
        return null;
    }

    function lerp(a, b, t) {
        return a.map((x, i) => x + (b[i] - x) * t);
    }

    function slerp(q0, q1, t) {
        let b = q1.slice();
        let dot = q0.reduce((s, v, i) => s + v * b[i], 0);
        if (dot < 0) { b = b.map((v) => -v); dot = -dot; }
        let out;
        if (dot > 0.9995) {
            out = lerp(q0, b, t);
        } else {
            const theta = Math.acos(Math.min(1, Math.max(-1, dot)));
            const s0 = Math.sin((1 - t) * theta) / Math.sin(theta);
            const s1 = Math.sin(t * theta) / Math.sin(theta);
            out = q0.map((v, i) => s0 * v + s1 * b[i]);
        }
        const norm = Math.sqrt(out.reduce((s, v) => s + v * v, 0)) || 1;
        return out.map((v) => v / norm);
    }

    function clone(obj) {
        return JSON.parse(JSON.stringify(obj));
    }

    /**
     * Whether two coordinate values are the same geometry, to a micrometre.
     *
     * Not string equality: the view goes through the origin shift and back
     * (pc-wire toLocal/toStored), which rounds, so an untouched object would
     * otherwise look edited and become a keyframe.
     */
    function sameCoordinates(a, b) {
        if (typeof a === 'number' && typeof b === 'number') return Math.abs(a - b) < 1e-4;
        if (Array.isArray(a) && Array.isArray(b)) {
            return a.length === b.length && a.every((v, i) => sameCoordinates(v, b[i]));
        }
        if (a && b && typeof a === 'object' && typeof b === 'object') {
            const keys = Object.keys(a);
            return keys.length === Object.keys(b).length
                && keys.every((k) => sameCoordinates(a[k], b[k]));
        }
        return a === b;
    }

    /** A stored copy: no view-only keys. */
    function storedCopy(obj) {
        const out = clone(obj);
        delete out.interpolated;
        delete out._from;
        delete out._fromAttrs;
        return out;
    }

    /** `{track_id: [keyframe objects sorted by frame]}`. */
    function tracksOf(store) {
        const out = {};
        (store || []).forEach((obj) => {
            if (!obj || obj.track_id === undefined || obj.track_id === null
                    || !Number.isInteger(obj.frame)) return;
            (out[obj.track_id] = out[obj.track_id] || []).push(obj);
        });
        Object.values(out).forEach((list) => list.sort((a, b) => a.frame - b.frame));
        return out;
    }

    /** One track at `frame`: a keyframe copy, an interpolation, or null. */
    function objectAt(keyframes, frame) {
        if (!keyframes.length || frame < keyframes[0].frame
                || frame > keyframes[keyframes.length - 1].frame) return null;
        for (let i = 0; i < keyframes.length; i++) {
            const k = keyframes[i];
            if (k.frame === frame) return clone(k);
            if (k.frame > frame) {
                const a = keyframes[i - 1];
                const t = (frame - a.frame) / (k.frame - a.frame);
                const out = clone(a);
                out.frame = frame;
                out.interpolated = true;
                const ca = a.coordinates, cb = k.coordinates;
                if (a.type === 'cuboid_3d' && k.type === 'cuboid_3d' && ca && cb) {
                    out.coordinates = Object.assign({}, ca, {
                        center: lerp(ca.center, cb.center, t),
                        size: lerp(ca.size, cb.size, t),
                        rotation: slerp(ca.rotation || [0, 0, 0, 1],
                                        cb.rotation || [0, 0, 0, 1], t),
                    });
                } else if (a.type === 'point_3d' && k.type === 'point_3d'
                           && Array.isArray(ca) && Array.isArray(cb)) {
                    out.coordinates = lerp(ca, cb, t);
                } else {
                    // Polylines and painted points do not interpolate: they
                    // appear only on their keyframes.
                    return null;
                }
                // The geometry the view started with, so a merge can tell an
                // edited interpolation (which becomes a keyframe) from one
                // that was only looked at. The attributes too: changing a
                // per_keyframe one on an in-between frame also makes one.
                out._from = clone(out.coordinates);
                out._fromAttrs = clone(out.attributes || {});
                return out;
            }
        }
        return null;
    }

    function trackOrder(a, b) {
        return String(a).localeCompare(String(b), undefined, { numeric: true });
    }

    /** Every track's object at `frame`, ordered by track id. */
    function viewAt(store, frame) {
        const tracks = tracksOf(store);
        return Object.keys(tracks).sort(trackOrder)
            .map((id) => objectAt(tracks[id], frame))
            .filter(Boolean);
    }

    /**
     * This page's id nonce. In a live session two members' browsers each
     * number their first track 1; the nonce keeps "t1" drawn here apart from
     * "t1" drawn there, which would otherwise merge into one track.
     */
    const NONCE = Math.random().toString(36).slice(2, 8) || 'x';
    let idCounter = 0;

    /**
     * A fresh element id, unique on this page and across pages. The server
     * merges a shared answer element by element by `id`; a stored keyframe is
     * one element, so each gets its own.
     */
    function newId(prefix) {
        idCounter += 1;
        return `${prefix || 'pc'}_${NONCE}_${idCounter}`;
    }

    /**
     * The next unused track id: t1_<nonce>, t2_<nonce>, ... Numbered past
     * every restored id, the old bare `t7` included, so tracks still read in
     * order. Restored ids are never renamed.
     */
    function nextTrackId(store) {
        let n = 0;
        (store || []).forEach((obj) => {
            const m = /^t(\d+)(?:_[a-z0-9]+)?$/.exec(String(obj && obj.track_id));
            if (m) n = Math.max(n, parseInt(m[1], 10));
        });
        return `t${n + 1}_${NONCE}`;
    }

    /**
     * Merge the current frame's view (in the store's coordinates) back into
     * the store.
     *
     * An interpolated object whose geometry changed since the view was built
     * becomes a keyframe at `frame`, as does one whose `keyframeAttributes`
     * (the per_keyframe attribute names) changed; an unchanged one stays
     * interpolated and is not stored. A new object gets `frame` and a fresh
     * track id. Keyframes missing from the view were deleted. Label, colour
     * and the other attributes belong to the track, so the view's values are
     * copied to every keyframe of the track; a per_keyframe attribute stays
     * on its own keyframe and holds until the next one.
     *
     * Mutates the view objects (track id, frame, the `interpolated` flag) so
     * the caller can copy them back. Returns the new store.
     */
    function mergeView(store, frame, view, keyframeAttributes) {
        const perKeyframe = new Set(keyframeAttributes || []);
        const changedAttributes = (obj) => [...perKeyframe].some((name) =>
            JSON.stringify((obj.attributes || {})[name]) !== JSON.stringify((obj._fromAttrs || {})[name]));
        const merged = (store || []).filter((obj) => obj.frame !== frame);
        view.forEach((obj) => {
            if (obj.track_id === undefined || obj.track_id === null) {
                obj.track_id = nextTrackId(merged.concat(view));
                if (obj.id === undefined || obj.id === null || obj.id === '') obj.id = newId('pc');
            }
            obj.frame = frame;
            if (obj.interpolated) {
                if (sameCoordinates(obj._from, obj.coordinates) && !changedAttributes(obj)) return;
                delete obj.interpolated;
                delete obj._from;
                delete obj._fromAttrs;
                // A new keyframe: the id it was cloned with belongs to the
                // keyframe it was interpolated from.
                obj.id = newId('pc');
            }
            merged.push(storedCopy(obj));
        });
        view.forEach((obj) => {
            merged.forEach((k) => {
                if (k.track_id !== obj.track_id) return;
                k.label = obj.label;
                if (obj.color !== undefined) k.color = obj.color;
                if (k.frame === frame) return;   // the view's own copy, stored above
                const attributes = {};
                Object.entries(k.attributes || {}).forEach(([name, value]) => {
                    if (perKeyframe.has(name)) attributes[name] = value;
                });
                Object.entries(obj.attributes || {}).forEach(([name, value]) => {
                    if (!perKeyframe.has(name)) attributes[name] = clone(value);
                });
                k.attributes = attributes;
            });
        });
        // Frame, then track: the saved value reads in order.
        return merged.sort((a, b) => (a.frame - b.frame) || trackOrder(a.track_id, b.track_id));
    }

    /** A keyframe at `frame + 1` copied from `obj`, replacing one there. */
    function copyForward(store, obj, frame) {
        const next = frame + 1;
        const copy = storedCopy(obj);
        copy.frame = next;
        // Its own element: the replaced keyframe's id if there was one, else
        // a new one, never the id of the keyframe it was copied from.
        const replaced = (store || []).find((k) => k && k.track_id === obj.track_id && k.frame === next);
        copy.id = (replaced && replaced.id !== undefined && replaced.id !== null && replaced.id !== '')
            ? replaced.id : newId('pc');
        return (store || []).filter((k) => !(k.track_id === obj.track_id && k.frame === next))
            .concat([copy]);
    }

    function deleteTrack(store, trackId) {
        return (store || []).filter((k) => k.track_id !== trackId);
    }

    // ---------------------------------------------------------------
    // Ego poses (potato/media/poses.py holds the same rules).
    //
    // A pose maps a frame's sensor coordinates to world coordinates. With a
    // pose per frame the viewer moves every frame's points into one world
    // frame, so a parked car stays put while the vehicle drives past it and
    // the interpolation between keyframes follows the road, not the car's
    // bonnet. Stored annotations are then in world coordinates.
    // ---------------------------------------------------------------

    function finite(v) {
        return typeof v === 'number' && Number.isFinite(v);
    }

    function quatToMatrix(x, y, z, w) {
        const n = Math.sqrt(x * x + y * y + z * z + w * w);
        if (!n) return null;
        x /= n; y /= n; z /= n; w /= n;
        return [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]];
    }

    /**
     * One pose as a 4x4 matrix, or null. A 4x4 or 3x4 matrix (nested or
     * flat), `{translation, rotation: [w, x, y, z]}` (nuScenes) or
     * `{translation, quaternion: [x, y, z, w]}`.
     */
    /**
     * Whether a 4x4 is a rigid transform: rotation part orthonormal with
     * determinant +1 (no scale, shear or reflection) and last row 0 0 0 1.
     * The same rule as potato/media/poses.py, so the viewer and the export
     * never place the same boxes differently.
     */
    function isRigid(m) {
        const last = m[3];
        if (Math.abs(last[0]) > 1e-6 || Math.abs(last[1]) > 1e-6
            || Math.abs(last[2]) > 1e-6 || Math.abs(last[3] - 1) > 1e-6) return false;
        for (let i = 0; i < 3; i++) {
            for (let j = 0; j < 3; j++) {
                const dot = m[0][i] * m[0][j] + m[1][i] * m[1][j] + m[2][i] * m[2][j];
                if (Math.abs(dot - (i === j ? 1 : 0)) > 1e-3) return false;
            }
        }
        const det = m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
            - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
            + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]);
        return det > 0;
    }

    function parsePose(v) {
        if (v && !Array.isArray(v) && typeof v === 'object') {
            const t = v.translation;
            if (!Array.isArray(t) || t.length !== 3 || !t.every(finite)) return null;
            if (v.quaternion != null && v.rotation != null) return null;   // ambiguous
            let q = null;
            if (Array.isArray(v.quaternion) && v.quaternion.length === 4) q = v.quaternion;
            else if (Array.isArray(v.rotation) && v.rotation.length === 4) {
                q = [v.rotation[1], v.rotation[2], v.rotation[3], v.rotation[0]];
            }
            if (!q || !q.every(finite)) return null;
            const r = quatToMatrix(q[0], q[1], q[2], q[3]);
            if (!r) return null;
            return [r[0].concat([t[0]]), r[1].concat([t[1]]), r[2].concat([t[2]]),
                    [0, 0, 0, 1]];
        }
        if (!Array.isArray(v)) return null;
        const flat = [].concat(...v.map((row) => (Array.isArray(row) ? row : [row])));
        if (!flat.every(finite)) return null;
        if (flat.length === 12) flat.push(0, 0, 0, 1);
        if (flat.length !== 16) return null;
        const m = [flat.slice(0, 4), flat.slice(4, 8), flat.slice(8, 12), flat.slice(12, 16)];
        return isRigid(m) ? m : null;
    }

    /**
     * The sequence's poses, one 4x4 per frame, or null when there are none.
     * Poses that do not match the frames one to one, or any that cannot be
     * read, give null and a reason: half a sequence in world coordinates
     * would mix two frames of reference in one store.
     */
    function posesOf(value, frames, extra) {
        let raw = value && !Array.isArray(value) && typeof value === 'object'
            ? value.poses : null;
        if (raw == null) raw = extra;
        if (raw == null) return { poses: null, problem: null };
        if (!Array.isArray(raw)) return { poses: null, problem: 'poses must be a list' };
        if (frames && raw.length !== frames.length) {
            return { poses: null,
                     problem: `${raw.length} poses for ${frames.length} frames` };
        }
        const out = raw.map(parsePose);
        const bad = out.findIndex((m) => !m);
        if (bad >= 0) return { poses: null, problem: `frame ${bad + 1}'s pose is unreadable` };
        return { poses: out, problem: null };
    }

    function applyPose(m, p) {
        return [0, 1, 2].map((i) => m[i][0] * p[0] + m[i][1] * p[1] + m[i][2] * p[2] + m[i][3]);
    }

    function invertPose(m) {
        const rt = [0, 1, 2].map((i) => [0, 1, 2].map((j) => m[j][i]));
        const t = [m[0][3], m[1][3], m[2][3]];
        const nt = [0, 1, 2].map((i) => -(rt[i][0] * t[0] + rt[i][1] * t[1] + rt[i][2] * t[2]));
        return [rt[0].concat([nt[0]]), rt[1].concat([nt[1]]), rt[2].concat([nt[2]]),
                [0, 0, 0, 1]];
    }

    /**
     * The viewer's fixed origin for a world-frame sequence: where the first
     * frame's own origin lands in the world, to the metre. One origin for
     * every frame keeps stored annotations in world coordinates.
     */
    function worldOrigin(pose0, frameOrigin0) {
        return applyPose(pose0, frameOrigin0 || [0, 0, 0]).map(Math.round);
    }

    /**
     * Positions of one frame (local to its own origin `o`) moved to local
     * world coordinates (relative to `origin`): R (p + o) + t - origin.
     * Returns a new Float32Array; the cached frame is not touched.
     */
    function positionsInWorld(positions, count, pose, frameOrigin, origin) {
        const o = frameOrigin || [0, 0, 0];
        const r = pose;
        const d = applyPose(pose, o).map((v, i) => v - origin[i]);
        const out = new Float32Array(count * 3);
        for (let k = 0; k < count; k++) {
            const x = positions[k * 3], y = positions[k * 3 + 1], z = positions[k * 3 + 2];
            out[k * 3] = r[0][0] * x + r[0][1] * y + r[0][2] * z + d[0];
            out[k * 3 + 1] = r[1][0] * x + r[1][1] * y + r[1][2] * z + d[1];
            out[k * 3 + 2] = r[2][0] * x + r[2][1] * y + r[2][2] * z + d[2];
        }
        return out;
    }

    const api = {
        framesOf, objectAt, viewAt, tracksOf, mergeView, copyForward, deleteTrack,
        nextTrackId, newId, sameCoordinates, slerp,
        parsePose, posesOf, applyPose, invertPose, worldOrigin, positionsInWorld,
    };
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    if (root) root.PointCloudSequence = api;
})(typeof window !== 'undefined' ? window
    : (typeof globalThis !== 'undefined' ? globalThis : null));
