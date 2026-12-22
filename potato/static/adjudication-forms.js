/**
 * Adjudication Forms Module
 *
 * Custom compact decision forms for each annotation schema type.
 * These forms show annotator choices inline and let the adjudicator
 * pick from existing annotations or create their own.
 */

window.AdjudicationForms = (function () {
    'use strict';

    //: Identity classes, used ONLY where annotators' work is drawn on top of
    //: each other -- span outlines on the text, shapes on the image, dots on a
    //: shared likert track -- and a chip needs a swatch to say whose is whose.
    //: Each class sets --who to one of the --adj-annotator-N tokens in
    //: adjudication.css. Label chips stay neutral: colour there used to give
    //: user_1 the amber of the warning badges beside it.
    const CHIP_COLORS = [
        'adj-who-0', 'adj-who-1', 'adj-who-2', 'adj-who-3',
        'adj-who-4', 'adj-who-5', 'adj-who-6', 'adj-who-7'
    ];

    // Map annotator names to consistent colors
    let annotatorColorMap = {};
    let colorIndex = 0;

    //: schema name -> the annotator answers renderAdoptForm offered, in the
    //: order its radios index into. Reset per item by resetColors().
    var adoptValues = {};

    function getAnnotatorColor(annotatorId) {
        if (!(annotatorId in annotatorColorMap)) {
            annotatorColorMap[annotatorId] = CHIP_COLORS[colorIndex % CHIP_COLORS.length];
            colorIndex++;
        }
        return annotatorColorMap[annotatorId];
    }

    function resetColors() {
        annotatorColorMap = {};
        colorIndex = 0;
        // Same lifetime: both are per-item state, and a stale adopt list would
        // resolve a radio index against the previous item's answers.
        adoptValues = {};
    }

    /**
     * Format milliseconds as human-readable time
     */
    function formatTime(ms) {
        if (!ms || ms <= 0) return '';
        var seconds = Math.round(ms / 1000);
        if (seconds < 60) return seconds + 's';
        var minutes = Math.floor(seconds / 60);
        var secs = seconds % 60;
        return minutes + 'm' + (secs > 0 ? secs + 's' : '');
    }

    /**
     * Create annotator chip HTML
     */
    function createChip(annotatorId, timing, fastWarningMs) {
        // The id the server sent. Under `show_annotator_names: false` the
        // server already substituted a per-item alias ("Annotator 1"), so
        // there is nothing left to hide here -- and collapsing every
        // annotator to the same literal removed the one thing the panes
        // need, which is telling two answers by the same person apart.
        var name = annotatorId;
        var timeStr = formatTime(timing);
        var isWarning = fastWarningMs > 0 && timing > 0 && timing < fastWarningMs;

        // Timing only. The fast-decision warning is shown once, on the
        // annotator's overview row; repeated on every chip it appeared once
        // per option per schema for the same fact.
        var timingHtml = '';
        if (timeStr) {
            timingHtml = '<span class="adj-chip-timing' + (isWarning ? ' adj-chip-timing-fast' : '') + '">' +
                timeStr + '</span>';
        }

        return '<span class="adj-annotator-chip" ' +
            'data-annotator="' + escapeHtml(annotatorId) + '" title="' + escapeHtml(annotatorId) + '">' +
            escapeHtml(name) + timingHtml + '</span>';
    }

    /**
     * A chip that also carries the annotator's identity swatch, for the forms
     * whose overlays are drawn in that colour (spans, shapes, segments).
     */
    function createIdentityChip(annotatorId, timing) {
        var timeStr = formatTime(timing);
        return '<span class="adj-annotator-chip ' + getAnnotatorColor(annotatorId) + '" ' +
            'data-annotator="' + escapeHtml(annotatorId) + '" title="' + escapeHtml(annotatorId) + '">' +
            '<span class="adj-swatch" aria-hidden="true"></span>' +
            escapeHtml(annotatorId) +
            (timeStr ? ' <span class="adj-chip-timing">' + timeStr + '</span>' : '') +
            '</span>';
    }

    /**
     * Get timing data for an annotator on this item
     */
    function getTimingMs(behavioralData, annotatorId) {
        if (!behavioralData || !behavioralData[annotatorId]) return 0;
        var bd = behavioralData[annotatorId];
        return bd.total_time_ms || bd.totalTimeMs || 0;
    }

    /**
     * Render a radio/single-choice schema form
     */
    function renderRadioForm(schema, annotations, behavioralData, config) {
        var labels = schema.labels || [];
        var schemaName = schema.name || '';

        // Build label -> annotators mapping
        var labelToAnnotators = {};
        labels.forEach(function(l) {
            var labelName = typeof l === 'string' ? l : l.name || l;
            labelToAnnotators[labelName] = [];
        });

        Object.keys(annotations).forEach(function(userId) {
            var userAnn = annotations[userId];
            if (!userAnn[schemaName]) return;

            var val = userAnn[schemaName];
            // Handle different annotation formats
            if (typeof val === 'object' && val !== null) {
                Object.keys(val).forEach(function(k) {
                    if (val[k] === true || val[k] === 'true' || val[k] === 1) {
                        if (!labelToAnnotators[k]) labelToAnnotators[k] = [];
                        labelToAnnotators[k].push(userId);
                    }
                });
            } else {
                var strVal = String(val);
                if (!labelToAnnotators[strVal]) labelToAnnotators[strVal] = [];
                labelToAnnotators[strVal].push(userId);
            }
        });

        var html = '<div class="adj-radio-options" data-schema="' + schemaName + '">';
        labels.forEach(function(l) {
            var labelName = typeof l === 'string' ? l : l.name || l;
            var annotators = labelToAnnotators[labelName] || [];

            var chipsHtml = '';
            annotators.forEach(function(uid) {
                var timing = getTimingMs(behavioralData, uid);
                chipsHtml += createChip(uid, timing, config.fast_decision_warning_ms);
            });

            html += '<label class="adj-radio-option" data-value="' + labelName + '">' +
                '<input type="radio" name="adj-radio-' + schemaName + '" value="' + labelName + '">' +
                '<span class="adj-radio-label">' + labelName + '</span>' +
                '<span class="adj-annotator-chips">' + chipsHtml + '</span>' +
                '</label>';
        });
        html += '</div>';

        return html;
    }

    /**
     * Render a multiselect/checkbox schema form
     */
    function renderMultiselectForm(schema, annotations, behavioralData, config) {
        var labels = schema.labels || [];
        var schemaName = schema.name || '';

        // Build label -> annotators mapping
        var labelToAnnotators = {};
        labels.forEach(function(l) {
            var labelName = typeof l === 'string' ? l : l.name || l;
            labelToAnnotators[labelName] = [];
        });

        Object.keys(annotations).forEach(function(userId) {
            var userAnn = annotations[userId];
            if (!userAnn[schemaName]) return;

            var val = userAnn[schemaName];
            if (typeof val === 'object' && val !== null) {
                Object.keys(val).forEach(function(k) {
                    if (val[k] === true || val[k] === 'true' || val[k] === 1) {
                        if (!labelToAnnotators[k]) labelToAnnotators[k] = [];
                        labelToAnnotators[k].push(userId);
                    }
                });
            }
        });

        var html = '<div class="adj-checkbox-options" data-schema="' + schemaName + '">';
        labels.forEach(function(l) {
            var labelName = typeof l === 'string' ? l : l.name || l;
            var annotators = labelToAnnotators[labelName] || [];

            var chipsHtml = '';
            annotators.forEach(function(uid) {
                var timing = getTimingMs(behavioralData, uid);
                chipsHtml += createChip(uid, timing, config.fast_decision_warning_ms);
            });

            html += '<label class="adj-checkbox-option" data-value="' + labelName + '">' +
                '<input type="checkbox" name="adj-check-' + schemaName + '" value="' + labelName + '">' +
                '<span class="adj-radio-label">' + labelName + '</span>' +
                '<span class="adj-annotator-chips">' + chipsHtml + '</span>' +
                '</label>';
        });
        html += '</div>';

        return html;
    }

    /**
     * Render a likert scale form
     */
    function renderLikertForm(schema, annotations, behavioralData, config) {
        var schemaName = schema.name || '';
        var minVal = schema.min_value || 1;
        var maxVal = schema.max_value || 5;
        var size = schema.size || maxVal;

        // Collect annotator values
        var annotatorValues = {};
        Object.keys(annotations).forEach(function(userId) {
            var userAnn = annotations[userId];
            if (!userAnn[schemaName]) return;

            var val = userAnn[schemaName];
            if (typeof val === 'object' && val !== null) {
                // Find the selected value in the dict
                Object.keys(val).forEach(function(k) {
                    if (val[k] === true || val[k] === 'true' || val[k] === 1) {
                        annotatorValues[userId] = parseInt(k);
                    }
                });
            } else {
                annotatorValues[userId] = parseInt(val) || 0;
            }
        });

        var range = maxVal - minVal;
        var html = '<div class="adj-likert-track" data-schema="' + schemaName + '">';
        html += '<div class="adj-likert-line"></div>';

        // Render annotator dots
        Object.keys(annotatorValues).forEach(function(uid) {
            var val = annotatorValues[uid];
            var pct = range > 0 ? ((val - minVal) / range * 100) : 50;
            var colorClass = getAnnotatorColor(uid);

            html += '<div class="adj-likert-dot ' + colorClass + '" style="left:' + pct + '%;" ' +
                'data-annotator="' + escapeHtml(uid) + '" data-value="' + escapeHtml(val) + '" ' +
                'title="' + escapeHtml(uid) + ': ' + escapeHtml(val) + '">' +
                '</div>';
            html += '<div class="adj-likert-dot-label" style="left:' + pct + '%">' + escapeHtml(uid) + ': ' + escapeHtml(val) + '</div>';
        });

        html += '</div>';
        html += '<div class="adj-likert-decision">';
        html += '<label for="adj-likert-' + schemaName + '">Your rating:</label>';
        html += '<input type="range" class="adj-likert-input form-range" ' +
            'id="adj-likert-' + schemaName + '" name="adj-likert-' + schemaName + '" ' +
            'min="' + minVal + '" max="' + maxVal + '" step="1" ' +
            'data-schema="' + schemaName + '">';
        html += '<span class="adj-likert-value" id="adj-likert-val-' + schemaName + '">-</span>';
        html += '</div>';

        return html;
    }

    /**
     * Render a text/textarea form with merge support
     */
    function renderTextForm(schema, annotations, behavioralData, config) {
        var schemaName = schema.name || '';

        var html = '<div class="adj-text-responses" data-schema="' + schemaName + '">';

        Object.keys(annotations).forEach(function(userId) {
            var userAnn = annotations[userId];
            if (!userAnn[schemaName]) return;

            var val = userAnn[schemaName];
            var text = '';
            if (typeof val === 'object' && val !== null) {
                text = Object.values(val).join('; ');
            } else {
                text = String(val);
            }

            var timing = getTimingMs(behavioralData, userId);
            var timeStr = formatTime(timing);

            html += '<div class="adj-text-response" data-annotator="' + escapeHtml(userId) + '">';
            html += '<div class="adj-text-response-header">';
            html += '<label class="adj-text-select-label">' +
                '<input type="checkbox" class="adj-text-select-cb" data-annotator="' + escapeHtml(userId) + '" data-schema="' + schemaName + '">' +
                '</label>';
            html += '<span class="adj-annotator-name">' +
                escapeHtml(userId) + '</span>';
            if (timeStr) {
                html += '<span class="adj-annotator-timing"><i class="fas fa-clock"></i> ' + timeStr + '</span>';
            }
            html += '</div>';
            html += '<div class="adj-text-response-body">' + escapeHtml(text) + '</div>';
            html += '</div>';
        });

        html += '</div>';
        html += '<div class="adj-text-merge-bar" data-schema="' + schemaName + '">';
        html += '<button type="button" class="adj-text-merge-btn" data-action="select" data-schema="' + schemaName + '">' +
            '<i class="fas fa-check"></i> Use Selected</button>';
        html += '<button type="button" class="adj-text-merge-btn" data-action="merge" data-schema="' + schemaName + '">' +
            '<i class="fas fa-code-merge"></i> Merge Selected</button>';
        html += '</div>';
        html += '<div class="adj-text-decision-area">';
        html += '<textarea name="adj-text-' + schemaName + '" data-schema="' + schemaName + '" ' +
            'placeholder="Enter your decision, select a response above, or use the merge button..."></textarea>';
        html += '</div>';

        return html;
    }

    /**
     * Render a slider form
     */
    function renderSliderForm(schema, annotations, behavioralData, config) {
        // Reuse likert rendering - sliders are visually similar
        return renderLikertForm(schema, annotations, behavioralData, config);
    }

    // Escapes quotes too: callers put the result in attribute values
    // (data-annotator, title, src) as well as element bodies, and the
    // usernames and item fields it receives are not the researcher's.
    function escapeHtml(text) {
        return String(text === null || text === undefined ? '' : text)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    }

    /**
     * Render a span annotation adjudication form.
     * Shows each annotator's spans as a list with adopt buttons.
     * The actual dashed overlays are rendered by adjudication.js on the text container.
     */
    function renderSpanForm(schema, spanAnnotations, behavioralData, config) {
        var schemaName = schema.name || '';

        var html = '<div class="adj-span-form" data-schema="' + schemaName + '">';
        html += '<div class="adj-span-instructions">' +
            '<i class="fas fa-info-circle"></i> ' +
            'Annotator spans are shown as dashed highlights on the text above. ' +
            'Click "Adopt" to accept a span, or select text to create your own.' +
            '</div>';

        // List each annotator's spans
        Object.keys(spanAnnotations).forEach(function(userId) {
            var spans = spanAnnotations[userId];
            if (!spans || spans.length === 0) return;

            var schemaSpans = spans.filter(function(s) {
                return s.schema === schemaName || !s.schema;
            });
            if (schemaSpans.length === 0) return;

            var colorClass = getAnnotatorColor(userId);
            var timing = getTimingMs(behavioralData, userId);
            var timeStr = formatTime(timing);

            html += '<div class="adj-span-annotator-group">';
            html += '<div class="adj-span-annotator-header">';
            html += createIdentityChip(userId, timing);
            html += '<button type="button" class="adj-span-adopt-all-btn" data-annotator="' + escapeHtml(userId) +
                '" data-schema="' + schemaName + '"><i class="fas fa-check-double"></i> Adopt All</button>';
            html += '</div>';

            schemaSpans.forEach(function(span, idx) {
                var spanTitle = span.title || span.name || '';
                var spanText = spanTitle || ('chars ' + span.start + '-' + span.end);
                html += '<div class="adj-span-item" data-span-idx="' + idx + '" data-annotator="' + escapeHtml(userId) + '">';
                html += '<span class="adj-span-label-badge ' + colorClass + '">' +
                    escapeHtml(span.name || 'span') + '</span>';
                html += '<span class="adj-span-text">' + escapeHtml(spanText) + '</span>';
                html += '<button type="button" class="adj-span-adopt-btn" ' +
                    'data-annotator="' + escapeHtml(userId) + '" data-span-idx="' + idx +
                    '" data-schema="' + schemaName + '">' +
                    '<i class="fas fa-check"></i> Adopt</button>';
                html += '</div>';
            });
            html += '</div>';
        });

        // Adopted spans list
        html += '<div class="adj-adopted-spans" data-schema="' + schemaName + '">';
        html += '<div class="adj-adopted-header"><strong>Your Decision Spans:</strong></div>';
        html += '<div class="adj-adopted-list" id="adj-adopted-list-' + schemaName + '">';
        html += '<span class="adj-adopted-empty">No spans adopted yet</span>';
        html += '</div>';
        html += '</div>';
        html += '</div>';

        return html;
    }

    /**
     * Render an image annotation adjudication form.
     * Shows side-by-side comparison of each annotator's bounding boxes.
     */
    /**
     * Describe one annotation object in a way an adjudicator can act on.
     *
     * The old version printed `x:10% y:20% w:30% h:40%` and produced an EMPTY
     * string for every non-box type, because it read `coordinates.x` — which
     * polygons (an array) and masks (no coordinates at all, only RLE) do not
     * have. Masks and polygons therefore appeared as an unlabelled checkbox
     * with no information whatsoever.
     */
    function describeShape(obj) {
        var coords = obj.coordinates;
        var type = obj.type || 'shape';

        if (type === 'mask') {
            var counts = (obj.rle && obj.rle.counts) || [];
            var pixels = 0;
            for (var i = 1; i < counts.length; i += 2) pixels += counts[i];
            var size = (obj.rle && obj.rle.size) || [];
            var pct = (size[0] && size[1])
                ? ' (' + (100 * pixels / (size[0] * size[1])).toFixed(1) + '% of image)' : '';
            return 'mask — ' + pixels.toLocaleString() + ' px' + pct;
        }
        if (Array.isArray(coords)) {
            return type + ' — ' + coords.length + ' points';
        }
        if (type === 'rotated_bbox' && coords) {
            return 'rotated box — centre x:' + Math.round((coords.cx || 0) * 100) +
                '% y:' + Math.round((coords.cy || 0) * 100) +
                '% w:' + Math.round((coords.width || 0) * 100) +
                '% h:' + Math.round((coords.height || 0) * 100) +
                '% ' + Math.round(coords.angle || 0) + '°';
        }
        if (coords && coords.width !== undefined) {
            return 'box — x:' + Math.round(coords.x * 100) + '% y:' + Math.round(coords.y * 100) +
                '% w:' + Math.round((coords.width || 0) * 100) +
                '% h:' + Math.round((coords.height || 0) * 100) + '%';
        }
        if (coords && coords.x !== undefined) {
            return 'point — x:' + Math.round(coords.x * 100) + '% y:' + Math.round(coords.y * 100) + '%';
        }
        return type;
    }

    /** Parse a stored image-annotation value into its object list. */
    function parseImageObjects(val) {
        try {
            if (typeof val === 'string') return JSON.parse(val) || [];
            if (Array.isArray(val)) return val;
            if (val && typeof val === 'object') {
                if (val._data !== undefined) return parseImageObjects(val._data);
                return [val];
            }
        } catch (e) { /* fall through */ }
        return [];
    }

    /**
     * An SVG overlay of one annotator's shapes on the image.
     *
     * Coordinates in a viewBox of 0..1 map straight onto the stored normalized
     * form, so no scaling maths is needed and the overlay cannot drift from
     * what was saved. Masks are drawn as their extent with a hatched fill —
     * honest about being an approximation, since SVG cannot render RLE, and far
     * more use than the nothing that was shown before.
     */
    function renderShapeOverlay(objects, imageUrl) {
        if (!imageUrl) return '';

        // Stroke and fill come from --who (adjudication.css), which the
        // enclosing annotator group sets; presentation attributes cannot read
        // a custom property, so colour is left to the stylesheet.
        var shapes = '';
        objects.forEach(function(obj, idx) {
            var c = obj.coordinates;
            // Annotator-submitted JSON: only numbers may reach the markup.
            var n = function (v) { var x = Number(v); return isFinite(x) ? x : 0; };
            var common = 'stroke-width="0.006" vector-effect="non-scaling-stroke" ' +
                'data-idx="' + idx + '"';
            if (obj.type === 'mask') {
                shapes += '<rect class="adj-shape adj-shape-mask" x="0.02" y="0.02" ' +
                    'width="0.96" height="0.96" stroke-dasharray="0.02 0.02" ' + common + '></rect>';
            } else if (Array.isArray(c)) {
                var pts = c.map(function(p) { return n(p && p.x) + ',' + n(p && p.y); }).join(' ');
                shapes += '<polygon class="adj-shape" points="' + pts + '" ' + common + '></polygon>';
            } else if (c && c.width !== undefined) {
                shapes += '<rect class="adj-shape" x="' + n(c.x) + '" y="' + n(c.y) + '" width="' + n(c.width) +
                    '" height="' + n(c.height) + '" ' + common + '></rect>';
            } else if (c && c.x !== undefined) {
                shapes += '<circle class="adj-shape adj-shape-point" cx="' + n(c.x) + '" cy="' + n(c.y) +
                    '" r="0.015" ' + common + '></circle>';
            }
        });

        return '<div class="adj-image-preview">' +
            '<img src="' + escapeHtml(imageUrl) + '" alt="Annotated image" loading="lazy">' +
            '<svg class="adj-image-overlay" viewBox="0 0 1 1" preserveAspectRatio="none" ' +
            'aria-hidden="true">' + shapes + '</svg></div>';
    }

    function renderImageForm(schema, annotations, behavioralData, config, imageUrl) {
        var schemaName = schema.name || '';

        var html = '<div class="adj-image-form" data-schema="' + schemaName + '">';
        html += '<div class="adj-complex-instructions">' +
            '<i class="fas fa-info-circle"></i> ' +
            'Each annotator\'s shapes are shown below. Select the ones to keep — ' +
            'your selection becomes the adjudicated annotation.' +
            '</div>';

        Object.keys(annotations).forEach(function(userId) {
            var userAnn = annotations[userId];
            if (userAnn[schemaName] === undefined) return;

            var objects = parseImageObjects(userAnn[schemaName]);
            if (objects.length === 0) return;

            var colorClass = getAnnotatorColor(userId);

            html += '<div class="adj-complex-annotator-group ' + colorClass + '">';
            html += '<div class="adj-complex-annotator-header">';
            html += createIdentityChip(userId, getTimingMs(behavioralData, userId));
            html += '<button type="button" class="adj-complex-adopt-all-btn" data-annotator="' + escapeHtml(userId) +
                '" data-schema="' + schemaName + '" data-type="image">' +
                '<i class="fas fa-check-double"></i> Adopt All</button>';
            html += '</div>';

            html += renderShapeOverlay(objects, imageUrl);

            objects.forEach(function(obj, idx) {
                var label = obj.label || obj.type || 'annotation';
                html += '<div class="adj-complex-item">';
                html += '<label><input type="checkbox" class="adj-complex-adopt-cb" data-annotator="' + escapeHtml(userId) +
                    '" data-idx="' + idx + '" data-schema="' + schemaName + '" data-type="image">';
                html += ' <span class="adj-span-label-badge ' + colorClass + '">' + escapeHtml(label) + '</span>';
                html += ' <span class="adj-complex-detail">' + escapeHtml(describeShape(obj)) + '</span>';
                html += '</label></div>';
            });
            html += '</div>';
        });

        html += '</div>';
        return html;
    }

    /**
     * Render an audio/video segment adjudication form.
     * Shows segment timelines from each annotator for comparison.
     */
    function renderMediaForm(schema, annotations, behavioralData, config, mediaType) {
        var schemaName = schema.name || '';

        var html = '<div class="adj-media-form" data-schema="' + schemaName + '" data-media-type="' + mediaType + '">';
        html += '<div class="adj-complex-instructions">' +
            '<i class="fas fa-info-circle"></i> ' +
            'Each annotator\'s ' + mediaType + ' segments are listed below. Select segments to include in your decision.' +
            '</div>';

        Object.keys(annotations).forEach(function(userId) {
            var userAnn = annotations[userId];
            if (!userAnn[schemaName]) return;

            var val = userAnn[schemaName];
            var data = {};
            try {
                if (typeof val === 'string') data = JSON.parse(val);
                else if (typeof val === 'object') data = val;
            } catch(e) { /* ignore */ }

            var segments = data.segments || [];
            if (segments.length === 0 && !data.id) return;

            var colorClass = getAnnotatorColor(userId);

            html += '<div class="adj-complex-annotator-group ' + colorClass + '">';
            html += '<div class="adj-complex-annotator-header">';
            html += createIdentityChip(userId, getTimingMs(behavioralData, userId));
            html += '<button type="button" class="adj-complex-adopt-all-btn" data-annotator="' + escapeHtml(userId) +
                '" data-schema="' + schemaName + '" data-type="' + mediaType + '">' +
                '<i class="fas fa-check-double"></i> Adopt All</button>';
            html += '</div>';

            segments.forEach(function(seg, idx) {
                var label = seg.label || seg.labelText || 'segment';
                var startT = formatMediaTime(seg.start_time || seg.startTime || 0);
                var endT = formatMediaTime(seg.end_time || seg.endTime || 0);
                html += '<div class="adj-complex-item">';
                html += '<label><input type="checkbox" class="adj-complex-adopt-cb" data-annotator="' + escapeHtml(userId) +
                    '" data-idx="' + idx + '" data-schema="' + schemaName + '" data-type="' + mediaType + '">';
                html += ' <span class="adj-span-label-badge ' + colorClass + '">' + escapeHtml(label) + '</span>';
                html += ' <span class="adj-complex-detail">' + startT + ' - ' + endT + '</span>';
                html += '</label></div>';
            });

            // Show keyframes if video
            if (mediaType === 'video' && data.keyframes) {
                var keyframes = data.keyframes;
                if (keyframes.length > 0) {
                    html += '<div class="adj-complex-sub-section">Keyframes:</div>';
                    keyframes.forEach(function(kf, idx) {
                        var kfLabel = kf.label || 'keyframe';
                        var kfTime = formatMediaTime(kf.time || 0);
                        html += '<div class="adj-complex-item">';
                        html += '<label><input type="checkbox" class="adj-complex-adopt-cb" data-annotator="' + escapeHtml(userId) +
                            '" data-idx="kf-' + idx + '" data-schema="' + schemaName + '" data-type="keyframe">';
                        html += ' <span class="adj-span-label-badge ' + colorClass + '">' + escapeHtml(kfLabel) + '</span>';
                        html += ' <span class="adj-complex-detail">@ ' + kfTime + '</span>';
                        html += '</label></div>';
                    });
                }
            }
            html += '</div>';
        });

        html += '</div>';
        return html;
    }

    /**
     * Format seconds as MM:SS
     */
    function formatMediaTime(seconds) {
        if (!seconds && seconds !== 0) return '0:00';
        var mins = Math.floor(seconds / 60);
        var secs = Math.round(seconds % 60);
        return mins + ':' + (secs < 10 ? '0' : '') + secs;
    }

    /**
     * Render the appropriate form for a schema type
     */
    //: Reader colours for the volume overlays, distinct from label colours.
    var READER_COLORS = ['#f59e0b', '#10b981', '#3b82f6', '#ec4899', '#8b5cf6', '#14b8a6'];

    /**
     * A volume decision: the scheme's own viewer, editable, started from one
     * reader's masks or from a consensus (majority vote, STAPLE), with each
     * reader's outline and a disagreement heat map to edit against. The
     * viewer is fetched and started by mountVolumeForms once this markup is
     * on the page. The decision is the edited masks.
     */
    function renderVolumeForm(schema, annotations) {
        var name = schema.name || '';
        var readers = Object.keys(annotations || {}).filter(function (u) {
            return annotations[u] && annotations[u][name];
        });
        if (!readers.length) {
            return '<p class="adj-adopt-empty">No annotator answered ' + escapeHtml(name) +
                ' on this item.</p>';
        }
        var html = '<div class="adj-volume" data-schema="' + escapeHtml(name) + '">';
        html += '<div class="adj-volume-controls">';
        html += '<label>Start from <select class="adj-volume-start" aria-label="Start the decision from">';
        html += '<option value="majority">Majority vote</option>';
        if (readers.length >= 3) html += '<option value="staple">STAPLE consensus</option>';
        readers.forEach(function (u) {
            html += '<option value="reader:' + escapeHtml(u) + '">' + escapeHtml(u) + '</option>';
        });
        html += '</select></label>';
        html += '<span class="adj-volume-readers" role="group" aria-label="Reader outlines">';
        readers.forEach(function (u, n) {
            html += '<label class="adj-volume-reader" style="--adj-reader-color: ' +
                READER_COLORS[n % READER_COLORS.length] + '"><input type="checkbox" checked ' +
                'class="adj-volume-layer" value="' + escapeHtml(u) + '"> ' + escapeHtml(u) + '</label>';
        });
        html += '</span>';
        html += '<label><input type="checkbox" class="adj-volume-heat"> Disagreement</label>';
        html += '</div>';
        html += '<div class="adj-volume-viewer"></div>';
        html += '<p class="adj-volume-status" role="status" aria-live="polite"></p>';
        html += '</div>';
        return html;
    }

    function parseVolume(value) {
        if (value && typeof value === 'object' && value._data !== undefined) value = value._data;
        if (typeof value === 'string') {
            try { value = JSON.parse(value); } catch (e) { return null; }
        }
        return value && typeof value === 'object' && value.masks ? value : null;
    }

    /** Start the viewers renderVolumeForm left placeholders for. */
    function mountVolumeForms(instanceId, annotations) {
        document.querySelectorAll('.adj-volume').forEach(function (box) {
            var schema = box.dataset.schema;
            var status = box.querySelector('.adj-volume-status');
            var readers = Object.keys(annotations || {}).filter(function (u) {
                return parseVolume((annotations[u] || {})[schema]);
            });
            fetch('/adjudicate/api/volume_viewer?schema=' + encodeURIComponent(schema) +
                  '&instance_id=' + encodeURIComponent(instanceId))
                .then(function (r) { return r.json().then(function (b) { return [r, b]; }); })
                .then(function (rb) {
                    if (!rb[0].ok) throw new Error(rb[1].error || ('HTTP ' + rb[0].status));
                    var mount = box.querySelector('.adj-volume-viewer');
                    mount.innerHTML = rb[1].html;     // its inline script does not run here
                    var container = mount.querySelector('.volume-annotation-container');
                    var input = container.querySelector('.annotation-data-input');
                    var manager = new window.VolumeAnnotationManager(container, input.id, rb[1].config);
                    container.annotationManager = manager;
                    box.volumeManager = manager;
                    return manager.init().then(function () { return manager; });
                })
                .then(function (manager) {
                    manager.setLayers(readers.map(function (u, n) {
                        return {name: u, color: READER_COLORS[n % READER_COLORS.length],
                                masks: parseVolume(annotations[u][schema]).masks};
                    }));
                    var start = box.querySelector('.adj-volume-start');
                    var apply = function () {
                        box.adjStart = start.value;
                        box.adjEdited = false;
                        if (start.value.indexOf('reader:') === 0) {
                            var who = start.value.slice(7);
                            manager.loadMasks(parseVolume(annotations[who][schema]).masks);
                            status.textContent = 'Started from ' + who + '\u2019s masks.';
                            box.adjEdited = false;
                            return;
                        }
                        status.textContent = 'Computing the consensus\u2026';
                        fetch('/adjudicate/api/volume_consensus', {
                            method: 'POST', headers: {'Content-Type': 'application/json'},
                            body: JSON.stringify({instance_id: instanceId, schema: schema,
                                                  method: start.value})
                        }).then(function (r) { return r.json().then(function (b) { return [r, b]; }); })
                          .then(function (rb) {
                              if (!rb[0].ok) throw new Error(rb[1].error || ('HTTP ' + rb[0].status));
                              manager.loadMasks(rb[1].masks);
                              box.adjEdited = false;
                              status.textContent = 'Started from the ' + (rb[1].method === 'staple'
                                  ? 'STAPLE consensus' : 'majority vote') + ' of ' + rb[1].readers +
                                  ' readers. Edit it into the decision.';
                          })
                          .catch(function (err) { status.textContent = 'Consensus failed: ' + err.message; });
                    };
                    start.addEventListener('change', apply);
                    apply();
                    box.querySelectorAll('.adj-volume-layer').forEach(function (cb) {
                        cb.addEventListener('change', function () { manager.showLayer(cb.value, cb.checked); });
                    });
                    box.querySelector('.adj-volume-heat').addEventListener('change', function (e) {
                        manager.showHeat(e.target.checked);
                    });
                    // Any edit after the start makes the decision the adjudicator's.
                    var input = box.querySelector('.annotation-data-input');
                    input.addEventListener('change', function () { box.adjEdited = true; });
                })
                .catch(function (err) {
                    status.textContent = 'The volume viewer could not start: ' + err.message;
                });
        });
    }

    function renderForm(schema, annotations, behavioralData, config, spanAnnotations, imageUrl) {
        var type = schema.annotation_type || '';

        switch (type) {
            case 'radio':
            case 'select':
                return renderRadioForm(schema, annotations, behavioralData, config);
            case 'multiselect':
                return renderMultiselectForm(schema, annotations, behavioralData, config);
            case 'likert':
                // A likert that declares `labels:` renders for the annotator as
                // a radio group over those words and stores one of them, so the
                // slider below would put the adjudicator's decision in a
                // different value space from the answers it adjudicates -- 3
                // against "Good", with the mapping written down nowhere. Mirror
                // generate_likert_layout's own condition instead.
                if (Array.isArray(schema.labels) && schema.labels.length) {
                    return renderRadioForm(schema, annotations, behavioralData, config);
                }
                return renderLikertForm(schema, annotations, behavioralData, config);
            case 'slider':
                return renderSliderForm(schema, annotations, behavioralData, config);
            case 'text':
            case 'textbox':
            case 'number':
                return renderTextForm(schema, annotations, behavioralData, config);
            case 'span':
                return renderSpanForm(schema, spanAnnotations || {}, behavioralData, config);
            case 'image_annotation':
                return renderImageForm(schema, annotations, behavioralData, config, imageUrl);
            case 'audio_annotation':
                return renderMediaForm(schema, annotations, behavioralData, config, 'audio');
            case 'video_annotation':
                return renderMediaForm(schema, annotations, behavioralData, config, 'video');
            case 'volume_annotation':
                return renderVolumeForm(schema, annotations);
            default:
                return renderAdoptForm(schema, annotations, behavioralData, config);
        }
    }

    /**
     * Fallback decision form: adopt one annotator's answer verbatim.
     *
     * Every type without a bespoke widget above used to render "Form not
     * available for type: X" and offer no control at all, so a task with
     * composite schemes produced a partial final record -- adjudication exists
     * to yield one final label per item, and on those schemes it yielded none.
     *
     * Adopting is the honest general control: the answers a constant_sum or a
     * taxonomy widget stores cannot be re-elicited from a generic input, but
     * choosing between the ones annotators gave is a real decision and it keeps
     * the adjudicated value in the same shape and value space as what it
     * resolves.
     */
    function renderAdoptForm(schema, annotations, behavioralData, config) {
        var schemaName = schema.name || '';
        var type = schema.annotation_type || '';

        var options = [];
        Object.keys(annotations).forEach(function (userId) {
            var userAnn = annotations[userId];
            if (!userAnn || !(schemaName in userAnn)) return;
            var val = userAnn[schemaName];
            if (val === null || val === undefined || val === '') return;
            options.push({ userId: userId, value: val });
        });

        if (options.length === 0) {
            return '<p class="adj-adopt-empty">No annotator answered ' +
                escapeHtml(schemaName) + ' on this item.</p>';
        }

        var html = '<div class="adj-adopt-options" data-schema="' +
            escapeHtml(schemaName) + '" data-type="' +
            escapeHtml(type) + '">';
        html += '<p class="adj-adopt-hint">Adopt one annotator’s answer as the decision:</p>';

        options.forEach(function (opt, idx) {
            var timing = getTimingMs(behavioralData, opt.userId);
            var chip = createChip(opt.userId, timing,
                config.fast_decision_warning_ms);
            html += '<label class="adj-adopt-option">' +
                '<input type="radio" name="adj-adopt-' + schemaName + '" ' +
                'value="' + idx + '" data-schema="' + schemaName + '" ' +
                'data-annotator="' + escapeHtml(opt.userId) + '">' +
                chip +
                '<span class="adj-adopt-value">' +
                escapeHtml(formatAnswer(opt.value)) +
                '</span></label>';
        });

        html += '</div>';
        // The raw values, so collectDecisions can store the answer itself
        // rather than an index into a list the server never saw.
        adoptValues[schemaName] = options.map(function (o) { return o.value; });
        return html;
    }

    //: Single fixed keys that name the widget's storage slot rather than a
    //: sub-question -- the value beside them IS the whole answer. Printing the
    //: key would show the adjudicator "selected_labels: Annotation,People"
    //: where the annotator only ever chose "Annotation, People".
    var PACKED_KEYS = ['selected_labels', 'rank_order', 'selection',
                       'scale_value', '_data'];

    /**
     * One-line rendering of any stored answer, for the adopt list.
     */
    function formatAnswer(val) {
        if (typeof val === 'string') return val;
        if (val === null || val === undefined) return '';
        if (Array.isArray(val)) return val.join(', ');
        if (typeof val === 'object') {
            var keys = Object.keys(val);
            if (keys.length === 1 && PACKED_KEYS.indexOf(keys[0]) !== -1) {
                return formatAnswer(val[keys[0]]);
            }
            return keys.map(function (k) {
                var v = val[k];
                // {label: label} and {label: true} both mean "the key is the
                // answer", so printing "Include: Include" would be noise.
                if (v === true || String(v) === String(k)) return k;
                return k + ': ' + v;
            }).join(', ');
        }
        return String(val);
    }

    /**
     * Collect decision values from all forms
     */
    function collectDecisions() {
        var decisions = {};
        var sources = {};
        var spanDecisions = [];

        // Radio forms
        document.querySelectorAll('.adj-radio-options').forEach(function(container) {
            var schema = container.dataset.schema;
            var checked = container.querySelector('input[type="radio"]:checked');
            if (checked) {
                decisions[schema] = checked.value;
                sources[schema] = 'adjudicator';
            }
        });

        // Checkbox forms
        document.querySelectorAll('.adj-checkbox-options').forEach(function(container) {
            var schema = container.dataset.schema;
            var checked = container.querySelectorAll('input[type="checkbox"]:checked');
            if (checked.length > 0) {
                var selected = {};
                checked.forEach(function(cb) {
                    selected[cb.value] = true;
                });
                decisions[schema] = selected;
                sources[schema] = 'adjudicator';
            }
        });

        // Likert/slider forms
        document.querySelectorAll('.adj-likert-input').forEach(function(input) {
            var schema = input.dataset.schema;
            if (input.value) {
                decisions[schema] = parseInt(input.value);
                sources[schema] = 'adjudicator';
            }
        });

        // Text forms
        document.querySelectorAll('.adj-text-decision-area textarea').forEach(function(textarea) {
            var schema = textarea.dataset.schema;
            if (textarea.value.trim()) {
                decisions[schema] = textarea.value.trim();
                sources[schema] = 'adjudicator';
            }
        });

        // Volume forms: the edited masks. Unchanged from one reader's start,
        // the value is that reader's; otherwise it is the adjudicator's.
        document.querySelectorAll('.adj-volume').forEach(function (box) {
            var manager = box.volumeManager;
            if (!manager || !manager._hasAnything()) return;
            var schema = box.dataset.schema;
            decisions[schema] = JSON.stringify(manager.serialize());
            sources[schema] = (!box.adjEdited && (box.adjStart || '').indexOf('reader:') === 0)
                ? box.adjStart.slice(7) : 'adjudicator';
        });

        // Adopt-an-answer forms (every type without a bespoke widget)
        document.querySelectorAll('.adj-adopt-options').forEach(function(container) {
            var schema = container.dataset.schema;
            var checked = container.querySelector('input[type="radio"]:checked');
            if (!checked) return;
            var values = adoptValues[schema] || [];
            var idx = parseInt(checked.value, 10);
            if (idx >= 0 && idx < values.length) {
                decisions[schema] = values[idx];
                // Not 'adjudicator': the value is an annotator's, unchanged.
                sources[schema] = checked.dataset.annotator || 'adjudicator';
            }
        });

        // Span decisions (collected from adopted spans store)
        if (window._adjAdoptedSpans) {
            Object.keys(window._adjAdoptedSpans).forEach(function(schema) {
                var spans = window._adjAdoptedSpans[schema];
                if (spans && spans.length > 0) {
                    spanDecisions = spanDecisions.concat(spans);
                    sources[schema] = 'adjudicator';
                }
            });
        }

        // Image/audio/video complex decisions (from checkboxes)
        document.querySelectorAll('.adj-image-form, .adj-media-form').forEach(function(form) {
            var schema = form.dataset.schema;
            var checked = form.querySelectorAll('.adj-complex-adopt-cb:checked');
            if (checked.length > 0) {
                var adopted = [];
                checked.forEach(function(cb) {
                    adopted.push({
                        annotator: cb.dataset.annotator,
                        idx: cb.dataset.idx,
                        type: cb.dataset.type
                    });
                });
                decisions[schema] = { adopted_annotations: adopted };
                sources[schema] = 'adjudicator';
            }
        });

        // "Nothing to mark here" rulings. Marks chosen for the same schema
        // are its answer, as on the annotation page.
        var nothingHere = [];
        document.querySelectorAll('.adj-nothing-here-cb:checked').forEach(function (cb) {
            var schema = cb.dataset.schema;
            if (schema && nothingHere.indexOf(schema) === -1) {
                nothingHere.push(schema);
                if (!sources[schema]) sources[schema] = 'adjudicator';
            }
        });

        return { decisions: decisions, sources: sources, spanDecisions: spanDecisions,
                 nothingHere: nothingHere };
    }

    /**
     * Bind interactive behaviors to forms
     */
    function bindFormEvents() {
        // Every option row is a <label> around its input, so the browser
        // already toggles the input on a click anywhere in the row. These
        // handlers used to toggle it again on click; the label's own
        // activation then toggled it back, so clicking a multiselect option's
        // text (or an error-type tag) changed nothing. Listen for the result
        // instead of re-doing the gesture.
        document.querySelectorAll('.adj-radio-options, .adj-adopt-options').forEach(function(container) {
            container.addEventListener('change', function() {
                container.querySelectorAll('.adj-radio-option').forEach(function(o) {
                    var input = o.querySelector('input[type="radio"]');
                    o.classList.toggle('selected', !!(input && input.checked));
                });
            });
        });

        document.querySelectorAll('.adj-checkbox-option, .adj-error-tag').forEach(function(option) {
            var cb = option.querySelector('input[type="checkbox"]');
            // Error tags live in the template and survive every item; bind once.
            if (!cb || cb.dataset.adjBound) return;
            cb.dataset.adjBound = '1';
            cb.addEventListener('change', function() {
                option.classList.toggle('selected', this.checked);
            });
        });

        // Likert dot clicks
        document.querySelectorAll('.adj-likert-dot').forEach(function(dot) {
            dot.addEventListener('click', function() {
                var val = this.dataset.value;
                var container = this.closest('.adj-likert-track');
                var schema = container.dataset.schema;
                var slider = document.querySelector('.adj-likert-input[data-schema="' + schema + '"]');
                if (slider) {
                    slider.value = val;
                    var valDisplay = document.getElementById('adj-likert-val-' + schema);
                    if (valDisplay) valDisplay.textContent = val;
                }
            });
        });

        // Likert slider value display
        document.querySelectorAll('.adj-likert-input').forEach(function(slider) {
            slider.addEventListener('input', function() {
                var schema = this.dataset.schema;
                var valDisplay = document.getElementById('adj-likert-val-' + schema);
                if (valDisplay) valDisplay.textContent = this.value;
            });
        });

        // Text response checkbox toggle styling
        document.querySelectorAll('.adj-text-response').forEach(function(resp) {
            resp.addEventListener('click', function(e) {
                // Don't toggle if clicking the checkbox itself
                if (e.target.type === 'checkbox') {
                    this.classList.toggle('selected', e.target.checked);
                    return;
                }
                var cb = this.querySelector('.adj-text-select-cb');
                if (cb) {
                    cb.checked = !cb.checked;
                    this.classList.toggle('selected', cb.checked);
                }
            });
        });

        // Text merge buttons
        document.querySelectorAll('.adj-text-merge-btn').forEach(function(btn) {
            btn.addEventListener('click', function() {
                var action = this.dataset.action;
                var schema = this.dataset.schema;
                var container = document.querySelector('.adj-text-responses[data-schema="' + schema + '"]');
                var textarea = document.querySelector('textarea[data-schema="' + schema + '"]');
                if (!container || !textarea) return;

                var selected = container.querySelectorAll('.adj-text-select-cb:checked');
                if (selected.length === 0) {
                    alert('Please select at least one response.');
                    return;
                }

                var texts = [];
                selected.forEach(function(cb) {
                    var resp = cb.closest('.adj-text-response');
                    var body = resp ? resp.querySelector('.adj-text-response-body') : null;
                    if (body) texts.push(body.textContent);
                });

                if (action === 'select') {
                    textarea.value = texts[0] || '';
                } else if (action === 'merge') {
                    textarea.value = texts.join('\n\n---\n\n');
                }
            });
        });

        // Span adopt buttons
        document.querySelectorAll('.adj-span-adopt-btn').forEach(function(btn) {
            btn.addEventListener('click', function(e) {
                e.stopPropagation();
                var annotator = this.dataset.annotator;
                var spanIdx = parseInt(this.dataset.spanIdx);
                var schema = this.dataset.schema;
                adoptSpan(schema, annotator, spanIdx);
            });
        });

        // Span adopt all buttons
        document.querySelectorAll('.adj-span-adopt-all-btn').forEach(function(btn) {
            btn.addEventListener('click', function(e) {
                e.stopPropagation();
                var annotator = this.dataset.annotator;
                var schema = this.dataset.schema;
                adoptAllSpans(schema, annotator);
            });
        });

        // Complex type adopt all buttons
        document.querySelectorAll('.adj-complex-adopt-all-btn').forEach(function(btn) {
            btn.addEventListener('click', function() {
                var annotator = this.dataset.annotator;
                var schema = this.dataset.schema;
                var group = this.closest('.adj-complex-annotator-group');
                if (group) {
                    group.querySelectorAll('.adj-complex-adopt-cb').forEach(function(cb) {
                        if (cb.dataset.annotator === annotator) cb.checked = true;
                    });
                }
            });
        });

        // Guideline flag toggle
        var guidelineFlag = document.getElementById('adj-guideline-flag');
        if (guidelineFlag && !guidelineFlag.dataset.adjBound) {
            guidelineFlag.dataset.adjBound = '1';
            guidelineFlag.addEventListener('change', function() {
                var notes = document.getElementById('adj-guideline-notes');
                if (notes) {
                    notes.classList.toggle('visible', this.checked);
                }
            });
        }
    }

    /**
     * Adopt a single span from an annotator's list
     */
    function adoptSpan(schema, annotator, spanIdx) {
        if (!window._adjSpanData) return;
        var annotatorSpans = (window._adjSpanData[annotator] || []).filter(function(s) {
            return s.schema === schema || !s.schema;
        });
        if (spanIdx >= annotatorSpans.length) return;

        var span = JSON.parse(JSON.stringify(annotatorSpans[spanIdx]));
        span._source = annotator;

        if (!window._adjAdoptedSpans) window._adjAdoptedSpans = {};
        if (!window._adjAdoptedSpans[schema]) window._adjAdoptedSpans[schema] = [];

        // Avoid duplicates
        var isDupe = window._adjAdoptedSpans[schema].some(function(s) {
            return s.start === span.start && s.end === span.end && s.name === span.name;
        });
        if (!isDupe) {
            window._adjAdoptedSpans[schema].push(span);
        }

        renderAdoptedSpansList(schema);
    }

    /**
     * Adopt all spans from an annotator
     */
    function adoptAllSpans(schema, annotator) {
        if (!window._adjSpanData) return;
        var annotatorSpans = (window._adjSpanData[annotator] || []).filter(function(s) {
            return s.schema === schema || !s.schema;
        });
        annotatorSpans.forEach(function(span, idx) {
            adoptSpan(schema, annotator, idx);
        });
    }

    /**
     * Remove an adopted span
     */
    function removeAdoptedSpan(schema, idx) {
        if (!window._adjAdoptedSpans || !window._adjAdoptedSpans[schema]) return;
        window._adjAdoptedSpans[schema].splice(idx, 1);
        renderAdoptedSpansList(schema);
    }

    /**
     * Render the list of adopted spans for a schema
     */
    function renderAdoptedSpansList(schema) {
        var listEl = document.getElementById('adj-adopted-list-' + schema);
        if (!listEl) return;

        var spans = (window._adjAdoptedSpans && window._adjAdoptedSpans[schema]) || [];
        if (spans.length === 0) {
            listEl.innerHTML = '<span class="adj-adopted-empty">No spans adopted yet</span>';
            return;
        }

        var html = '';
        spans.forEach(function(span, idx) {
            var source = span._source || 'unknown';
            html += '<div class="adj-adopted-span-item">';
            html += '<span class="adj-span-label-badge adj-span-label-badge-decided">' +
                escapeHtml(span.name || 'span') + '</span>';
            html += '<span class="adj-span-text">' + escapeHtml(span.title || ('chars ' + span.start + '-' + span.end)) + '</span>';
            html += '<span class="adj-adopted-source">from ' + escapeHtml(source) + '</span>';
            html += '<button type="button" class="adj-span-remove-btn" onclick="AdjudicationForms.removeAdoptedSpan(\'' +
                schema + '\', ' + idx + ')"><i class="fas fa-times"></i></button>';
            html += '</div>';
        });
        listEl.innerHTML = html;
    }

    // Public API
    return {
        renderForm: renderForm,
        mountVolumeForms: mountVolumeForms,
        collectDecisions: collectDecisions,
        bindFormEvents: bindFormEvents,
        resetColors: resetColors,
        getAnnotatorColor: getAnnotatorColor,
        createIdentityChip: createIdentityChip,
        formatTime: formatTime,
        escapeHtml: escapeHtml,
        formatAnswer: formatAnswer,
        adoptSpan: adoptSpan,
        adoptAllSpans: adoptAllSpans,
        removeAdoptedSpan: removeAdoptedSpan,
        renderAdoptedSpansList: renderAdoptedSpansList,
        CHIP_COLORS: CHIP_COLORS
    };
})();
