/**
 * Visual AI Assistant Manager
 *
 * Manages AI-powered suggestions for image and video annotation tasks.
 * Handles rendering suggestion overlays on Fabric.js canvas (images)
 * and Peaks.js timeline (video), with accept/reject UI.
 */

// `aiTextToSafeHtml` is defined in ai_assistant_manager.js, which loads
// first. The fallback keeps this file usable on a page that does not load
// that one, rather than throwing a ReferenceError the moment a hint arrives.
//
// Installed on `window`, not declared. This used to be
// `const aiTextToSafeHtml = window.aiTextToSafeHtml || ...`, and a top-level
// `const` naming a global that another classic script already declared is a
// SyntaxError: the whole file failed to parse on every page that loaded both,
// which is every image or video project with AI support, and the suggestion
// panel never existed.
if (typeof window.aiTextToSafeHtml !== 'function') {
    window.aiTextToSafeHtml = function (text) {
        return String(text == null ? '' : text)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    };
}


class VisualAIAssistantManager {
    /**
     * Create a VisualAIAssistantManager.
     * @param {Object} options - Configuration options
     * @param {string} options.annotationType - 'image_annotation' or 'video_annotation'
     * @param {number} options.annotationId - The annotation scheme index
     * @param {Object} options.annotationManager - Reference to ImageAnnotationManager or VideoAnnotationManager
     */
    constructor(options) {
        console.log('[VisualAI] Constructor called with options:', options);
        this.annotationType = options.annotationType;
        this.annotationId = options.annotationId;
        this.annotationManager = options.annotationManager;
        // Review-only mode: keep the suggestion controls, drop the buttons
        // that call the server.
        //
        // Text prompting runs its model in the BROWSER, so a project can have
        // suggestions to review with no AI endpoint configured anywhere.
        // Rendering Detect / Auto / Hint there gives the annotator three
        // buttons whose only possible outcome is an error, which is worse than
        // not offering them.
        this.serverAssists = options.serverAssists !== false;

        // Suggestion storage
        this.suggestions = [];
        this.suggestionObjects = new Map(); // Map suggestion ID to canvas/timeline objects

        // State
        this.isLoading = false;
        this.lastError = null;

        // UI elements
        this.toolbar = null;
        this.tooltipContainer = null;

        this._init();
        console.log('[VisualAI] Initialization complete, toolbar:', this.toolbar);
    }

    /**
     * Initialize the AI assistant.
     */
    _init() {
        this._createUI();
        this._setupEventListeners();
    }

    /**
     * Create the AI toolbar UI.
     */
    _createUI() {
        // Find the annotation container
        const container = this.annotationManager?.container ||
            document.querySelector('.image-annotation-container, .video-annotation-container');

        if (!container) {
            console.warn('[VisualAI] No annotation container found');
            return;
        }

        // The image and video schemes render the toolbar and an empty tooltip
        // container server-side. Adopt both: every result and error is written
        // into the tooltip container, so leaving it unset dropped them all.
        const existingToolbar = container.querySelector('.ai-toolbar');
        if (existingToolbar) {
            this.toolbar = existingToolbar;
            this.tooltipContainer = container.querySelector('.ai-tooltip-container');
            if (!this.tooltipContainer) {
                this.tooltipContainer = document.createElement('div');
                this.tooltipContainer.className = 'ai-tooltip-container';
                this.tooltipContainer.style.display = 'none';
                existingToolbar.after(this.tooltipContainer);
            }
            this._addStyles();
            return;
        }

        // Create AI toolbar
        this.toolbar = document.createElement('div');
        this.toolbar.className = 'ai-toolbar';
        const serverButtons = this.serverAssists ? `
            <div class="ai-toolbar-group">
                <span class="ai-toolbar-label">AI Assist:</span>
                <button type="button" class="ai-btn" data-action="detect" title="Detect objects">
                    <span class="ai-btn-icon">🔍</span> Detect
                </button>
                <button type="button" class="ai-btn" data-action="pre_annotate" title="Auto-annotate all">
                    <span class="ai-btn-icon">⚡</span> Auto
                </button>
                <button type="button" class="ai-btn" data-action="hint" title="Get a hint">
                    <span class="ai-btn-icon">💡</span> Hint
                </button>
            </div>` : '';
        this.toolbar.innerHTML = `
            ${serverButtons}
            <div class="ai-suggestion-controls" style="display: none;">
                <span class="suggestion-count">0 suggestions</span>
                <button type="button" class="ai-btn ai-btn-accept" data-action="accept-all" title="Accept all suggestions">
                    Accept All
                </button>
                <button type="button" class="ai-btn ai-btn-clear" data-action="clear" title="Clear all suggestions">
                    Clear
                </button>
            </div>
            <div class="ai-loading-indicator" style="display: none;">
                <span class="spinner"></span> Loading...
            </div>
        `;

        // Insert toolbar after the main toolbar
        const mainToolbar = container.querySelector('.image-annotation-toolbar, .video-annotation-toolbar');
        if (mainToolbar) {
            mainToolbar.after(this.toolbar);
        } else {
            container.prepend(this.toolbar);
        }

        // Create tooltip container for hints
        this.tooltipContainer = document.createElement('div');
        this.tooltipContainer.className = 'ai-tooltip-container';
        this.tooltipContainer.style.display = 'none';
        this.toolbar.after(this.tooltipContainer);

        // Add CSS styles
        this._addStyles();
        this._syncToolbarVisibility();
    }

    /**
     * Without the Detect/Auto/Hint group (text-prompt pages) the toolbar holds
     * only the suggestion controls and the loading indicator. Hide it while
     * both are hidden, or it draws as an empty bar above the image.
     */
    _syncToolbarVisibility() {
        if (!this.toolbar || this.toolbar.querySelector('.ai-toolbar-group')) return;
        const anyShown = Array.from(this.toolbar.children)
            .some(el => el.style.display !== 'none');
        this.toolbar.style.display = anyShown ? '' : 'none';
    }

    /**
     * Add CSS styles for the AI toolbar.
     */
    _addStyles() {
        if (document.getElementById('visual-ai-styles')) return;

        const styles = document.createElement('style');
        styles.id = 'visual-ai-styles';
        styles.textContent = `
            .ai-toolbar {
                display: flex;
                align-items: center;
                gap: 1rem;
                padding: 0.5rem 0.75rem;
                background: linear-gradient(to right, light-dark(#f0f9ff, #0e212f), light-dark(#e0f2fe, #112735));
                border: 1px solid light-dark(#bae6fd, #305669);
                border-radius: 0.375rem;
                margin-bottom: 0.5rem;
                flex-wrap: wrap;
            }

            .ai-toolbar-label {
                font-weight: 600;
                color: light-dark(#0369a1, #9bd1ef);
                font-size: 0.85rem;
            }

            .ai-toolbar-group {
                display: flex;
                flex-wrap: wrap;
                align-items: center;
                gap: 0.5rem;
                min-width: 0;
            }

            .ai-btn {
                display: inline-flex;
                align-items: center;
                gap: 0.25rem;
                padding: 0.375rem 0.75rem;
                background: light-dark(white, #1a1a1a);
                border: 1px solid #0ea5e9;
                border-radius: 0.25rem;
                color: #0284c7;
                font-size: 0.8rem;
                cursor: pointer;
                transition: all 0.15s ease;
            }

            .ai-btn:hover:not(:disabled) {
                background: #0ea5e9;
                color: white;
            }

            .ai-btn:disabled {
                opacity: 0.5;
                cursor: not-allowed;
            }

            /* A page-wide button reset removed the focus ring, so a keyboard
               user could not see which AI button had focus. */
            .ai-btn:focus-visible {
                outline: 2px solid #0284c7;
                outline-offset: 2px;
            }

            .ai-btn-icon {
                font-size: 0.9rem;
            }

            .ai-btn-accept {
                background: light-dark(#dcfce7, #143620);
                border-color: #22c55e;
                color: light-dark(#166534, #b5e5c7);
            }

            .ai-btn-accept:hover:not(:disabled) {
                background: #22c55e;
                color: white;
            }

            .ai-btn-clear {
                background: light-dark(#fee2e2, #341111);
                border-color: #ef4444;
                color: light-dark(#dc2626, #e3a1a1);
            }

            .ai-btn-clear:hover:not(:disabled) {
                background: #ef4444;
                color: white;
            }

            .ai-suggestion-controls {
                display: flex;
                align-items: center;
                gap: 0.5rem;
                margin-left: auto;
            }

            .suggestion-count {
                font-size: 0.8rem;
                color: light-dark(#64748b, #bac0c9);
            }

            .ai-loading-indicator {
                display: flex;
                align-items: center;
                gap: 0.5rem;
                color: light-dark(#0369a1, #9bd1ef);
                font-size: 0.8rem;
            }

            .ai-loading-indicator .spinner {
                width: 1rem;
                height: 1rem;
                border: 2px solid light-dark(#e0f2fe, #305269);
                border-top-color: #0ea5e9;
                border-radius: 50%;
                animation: spin 0.8s linear infinite;
            }

            @keyframes spin {
                to { transform: rotate(360deg); }
            }

            /* In the flow, directly under the AI toolbar. It was absolutely
               positioned at the bottom of the annotation container, which put
               a hint below the image, off screen, under the next question. */
            .ai-tooltip-container {
                position: relative;
                background: light-dark(#fef3c7, #413814);
                border: 1px solid #f59e0b;
                border-radius: 0.375rem;
                padding: 0.75rem 2.25rem 0.75rem 1rem;
                margin-bottom: 0.5rem;
                box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.1);
            }

            .ai-tooltip-container .hint-text {
                color: light-dark(#92400e, #e9bda2);
                font-size: 0.9rem;
                line-height: 1.4;
            }

            .ai-tooltip-container .close-btn {
                position: absolute;
                top: 0.5rem;
                right: 0.5rem;
                background: none;
                border: none;
                font-size: 1.25rem;
                color: light-dark(#92400e, #e9bda2);
                cursor: pointer;
                padding: 0;
                line-height: 1;
            }

            /* Suggestion overlay styles for canvas */
            .ai-suggestion-overlay {
                stroke-dasharray: 5, 5;
                stroke-width: 2;
                fill-opacity: 0.2;
            }

            .ai-suggestion-label {
                position: absolute;
                background: rgba(14, 165, 233, 0.9);
                color: white;
                font-size: 0.7rem;
                padding: 0.125rem 0.375rem;
                border-radius: 0.25rem;
                pointer-events: none;
                white-space: nowrap;
            }

            /* Suggestion controls on individual suggestions */
            .suggestion-actions {
                position: absolute;
                display: flex;
                gap: 0.25rem;
                transform: translateY(-100%);
                margin-top: -0.25rem;
            }

            .suggestion-actions button {
                padding: 0.125rem 0.375rem;
                font-size: 0.7rem;
                border: none;
                border-radius: 0.125rem;
                cursor: pointer;
            }

            .suggestion-actions .accept-btn {
                background: #22c55e;
                color: white;
            }

            .suggestion-actions .reject-btn {
                background: #ef4444;
                color: white;
            }

            /* Video timeline suggestion styles */
            .video-suggestion-segment {
                opacity: 0.6;
                stroke-dasharray: 4, 2;
            }

            .video-suggestion-segment:hover {
                opacity: 0.8;
            }

            /* Suggested object tracks, listed in the tooltip */
            .track-suggestion-list {
                list-style: none;
                margin: 0.375rem 0 0;
                padding: 0;
            }

            .track-suggestion {
                display: flex;
                flex-wrap: wrap;
                align-items: center;
                gap: 0.375rem;
                padding: 0.25rem 0;
            }

            .track-suggestion-label {
                font-weight: 600;
            }

            .track-suggestion-btn {
                padding: 0.125rem 0.5rem;
                font-size: 0.75rem;
                border: 1px solid #0ea5e9;
                border-radius: 0.25rem;
                background: light-dark(white, #1a1a1a);
                color: light-dark(#0369a1, #9bd1ef);
                cursor: pointer;
            }

            .track-suggestion-btn[data-decision="accept"] {
                border-color: #22c55e;
                color: light-dark(#166534, #b5e5c7);
            }

            .track-suggestion-btn:disabled {
                opacity: 0.5;
                cursor: not-allowed;
            }
        `;
        document.head.appendChild(styles);
    }

    /**
     * Set up event listeners for toolbar buttons.
     */
    _setupEventListeners() {
        if (!this.toolbar) {
            console.warn('[VisualAI] No toolbar found for event listeners');
            return;
        }

        console.log('[VisualAI] Setting up event listeners on toolbar');
        this.toolbar.addEventListener('click', (e) => {
            const btn = e.target.closest('.ai-btn');
            console.log('[VisualAI] Toolbar click, button:', btn);
            if (!btn || btn.disabled) return;

            const action = btn.dataset.action;
            console.log('[VisualAI] Button action:', action);
            switch (action) {
                case 'detect':
                case 'pre_annotate':
                case 'hint':
                case 'classification':
                case 'scene_detection':
                case 'keyframe_detection':
                case 'frame_classification':
                case 'tracking_suggestion':
                    this.requestSuggestion(action);
                    break;
                case 'critique':
                    // Not routed through requestSuggestion: critique POSTs the
                    // annotations that exist rather than GETting new ones, and
                    // its result is a review queue rather than canvas overlays.
                    this.requestCritique();
                    break;
                case 'accept-all':
                    this.acceptAllSuggestions();
                    break;
                case 'clear':
                    this.clearSuggestions();
                    break;
            }
        });

        // Close hint tooltip; accept or reject one suggested track.
        if (this.tooltipContainer) {
            this.tooltipContainer.addEventListener('click', (e) => {
                if (e.target.classList.contains('close-btn')) {
                    this.tooltipContainer.style.display = 'none';
                    return;
                }
                const btn = e.target.closest && e.target.closest('[data-track-suggestion]');
                if (!btn) return;
                const id = btn.dataset.trackSuggestion;
                if (btn.dataset.decision === 'accept') {
                    this.acceptSuggestion(id);
                } else {
                    this.rejectSuggestion(id);
                }
            });
        }
    }

    /**
     * Request AI suggestions from the server.
     * @param {string} aiAssistant - Type of assistance to request
     */
    async requestSuggestion(aiAssistant) {
        console.log('[VisualAI] requestSuggestion called with:', aiAssistant);
        if (this.isLoading) {
            console.log('[VisualAI] Already loading, skipping');
            return;
        }

        this.isLoading = true;
        this._showLoading(true);
        this.lastError = null;

        try {
            const url = `/api/get_ai_suggestion?annotationId=${this.annotationId}&aiAssistant=${aiAssistant}`;
            console.log('[VisualAI] Fetching:', url);
            const response = await fetch(url);

            if (!response.ok) {
                throw new Error(`HTTP error: ${response.status}`);
            }

            const data = await response.json();
            console.log('[VisualAI] Response data:', data);

            if (data.error) {
                throw new Error(data.error);
            }

            this._handleSuggestionResponse(aiAssistant, data);

        } catch (error) {
            console.error('[VisualAI] Error fetching suggestion:', error);
            this.lastError = error.message;
            this._showError(error.message);
        } finally {
            this.isLoading = false;
            this._showLoading(false);
        }
    }

    /**
     * Ask a vision model to review the annotations already on the canvas.
     *
     * Only meaningful for images: it crops each region, so there is nothing to
     * crop on a video timeline until tubelet critique exists.
     */
    async requestCritique() {
        if (this.annotationType !== 'image_annotation') {
            this._showError('Review is only available for image annotation.');
            return;
        }
        if (typeof AnnotationCritiqueReview === 'undefined') {
            this._showError('The review panel did not load. Reload the page.');
            return;
        }
        if (!this.critiqueReview) {
            this.critiqueReview = new AnnotationCritiqueReview(this.annotationManager);
        }
        this._showLoading(true);
        try {
            await this.critiqueReview.run();
        } finally {
            this._showLoading(false);
        }
    }

    /**
     * Handle the suggestion response from the server.
     * @param {string} assistantType - Type of assistant that responded
     * @param {Object} data - Response data
     */
    _handleSuggestionResponse(assistantType, data) {
        console.log('[VisualAI] _handleSuggestionResponse:', assistantType, data);

        // Which model produced this batch, so an accepted detection can name it
        // rather than exporting as an anonymous "a model did this".
        this.lastModel = data.model || '';

        // Handle hints differently
        if (assistantType === 'hint' && (data.hint || data.suggestive_choice)) {
            this._showHint(data);
            return;
        }

        // Handle detection results
        if (data.detections) {
            console.log('[VisualAI] Rendering detections:', data.detections.length);
            this._renderDetections(data.detections);
        } else {
            console.log('[VisualAI] No detections in response');
        }

        // Handle video segments
        if (data.segments) {
            this._renderVideoSegments(data.segments);
        }

        // Handle keyframes
        if (data.keyframes) {
            this._renderKeyframes(data.keyframes);
        }

        // Handle classification
        if (data.suggested_label) {
            this._showClassificationResult(data);
        }

        // Handle object tracks (tracking_suggestion)
        if (Array.isArray(data.tracks)) {
            this._renderTrackSuggestions(data.tracks);
        }

        // Update suggestion controls
        this._updateSuggestionControls();
    }

    /**
     * The video's TrackingUIManager (tracking-ui.js), or null outside
     * tracking mode. Looked up on each use: the tracker is built when the
     * video loads, which can be after this assistant.
     */
    _trackingManager() {
        const tracker = this.annotationManager && this.annotationManager.trackingManager;
        return (tracker && typeof tracker.createTrack === 'function') ? tracker : null;
    }

    /**
     * Hold suggested object tracks for review.
     *
     * Each position carries `time` (seconds): the server maps the model's
     * `frame_index`, an index into the frames it sampled, to the moment that
     * frame was taken from (ai_cache._sampled_frame_times). A position without
     * one cannot be placed and is skipped. Boxes are fractions of the picture.
     *
     * Pending tracks are listed in the tooltip with Accept / Reject, and drawn
     * dashed on the tracking canvas near their positions' times. Nothing is
     * added to the annotation until a track is accepted.
     *
     * @param {Array} tracks - [{track_id, label, positions: [{frame_index, time, bbox, confidence}]}]
     */
    _renderTrackSuggestions(tracks) {
        const stamp = Date.now();
        const unit = (v) => Math.min(1, Math.max(0, v));
        tracks.forEach((track, index) => {
            if (!track || !Array.isArray(track.positions)) return;
            const positions = track.positions
                .filter(p => p && Number.isFinite(p.time) && p.bbox
                        && ['x', 'y', 'width', 'height'].every(k => Number.isFinite(p.bbox[k])))
                .map(p => {
                    const x = unit(p.bbox.x);
                    const y = unit(p.bbox.y);
                    return {
                        time: p.time,
                        bbox: {
                            x: x,
                            y: y,
                            width: Math.min(Math.max(0, p.bbox.width), 1 - x),
                            height: Math.min(Math.max(0, p.bbox.height), 1 - y),
                        },
                        confidence: Number.isFinite(p.confidence) ? p.confidence : null,
                    };
                })
                .filter(p => p.bbox.width > 0 && p.bbox.height > 0)
                .sort((a, b) => a.time - b.time);
            if (!positions.length) return;
            this.suggestions.push({
                id: `suggestion_track_${stamp}_${index}`,
                type: 'track',
                data: {
                    label: String(track.label || 'object'),
                    positions: positions,
                    model: this.lastModel || '',
                },
            });
        });
        this._installTrackPreview();
        this._showTrackSuggestionList();
        this._redrawTracking();
    }

    /** Pending track suggestions. */
    _pendingTracks() {
        return this.suggestions.filter(s => s.type === 'track');
    }

    /**
     * List pending tracks in the tooltip, each with Accept / Reject. With
     * none left the list closes; with none suggested at all it says so.
     */
    _showTrackSuggestionList(emptyMessage) {
        if (!this.tooltipContainer) return;
        const pending = this._pendingTracks();
        if (!pending.length) {
            if (emptyMessage === false) {
                this.tooltipContainer.style.display = 'none';
                return;
            }
            this.tooltipContainer.innerHTML = `
                <button class="close-btn">&times;</button>
                <div class="hint-text">No object tracks were suggested for the sampled frames.</div>
            `;
            this.tooltipContainer.style.display = 'block';
            return;
        }
        const tracker = this._trackingManager();
        const rows = pending.map(s => {
            const positions = s.data.positions;
            const first = positions[0].time;
            const last = positions[positions.length - 1].time;
            const id = aiTextToSafeHtml(s.id);
            return `
                <li class="track-suggestion">
                    <span class="track-suggestion-label">${aiTextToSafeHtml(s.data.label)}</span>
                    ${positions.length} keyframe${positions.length === 1 ? '' : 's'},
                    ${first.toFixed(1)}&ndash;${last.toFixed(1)} s
                    <button type="button" class="track-suggestion-btn" data-track-suggestion="${id}"
                            data-decision="accept"${tracker ? '' : ' disabled'}>Accept</button>
                    <button type="button" class="track-suggestion-btn" data-track-suggestion="${id}"
                            data-decision="reject">Reject</button>
                </li>`;
        }).join('');
        this.tooltipContainer.innerHTML = `
            <button class="close-btn">&times;</button>
            <div class="hint-text">
                <strong>Suggested tracks</strong>
                (dashed on the video near each keyframe's time)
                <ul class="track-suggestion-list">${rows}</ul>
            </div>
        `;
        this.tooltipContainer.style.display = 'block';
    }

    /**
     * Draw pending tracks on the tracking canvas after the tracker draws.
     * Chained onto `afterRender`, which the point marks may already use.
     */
    _installTrackPreview() {
        const tracker = this._trackingManager();
        if (!tracker || tracker._aiTrackPreviewInstalled) return;
        const previous = tracker.afterRender;
        const self = this;
        tracker.afterRender = function (ctx) {
            if (previous) previous.call(this, ctx);
            self._drawTrackSuggestions(ctx, tracker);
        };
        tracker._aiTrackPreviewInstalled = true;
    }

    _redrawTracking() {
        const tracker = this._trackingManager();
        if (tracker && typeof tracker.renderOverlay === 'function') {
            try { tracker.renderOverlay(); } catch (e) { /* drawing is best effort */ }
        }
    }

    /**
     * The position of a suggested track to show at `time`, or null.
     *
     * The nearest one, within half the gap between its keyframes (at least
     * half a second), so a track sampled once a second shows continuously
     * while the object was seen and not across gaps where it was not.
     */
    static trackPositionAt(positions, time) {
        if (!positions || !positions.length || !Number.isFinite(time)) return null;
        let gap = Infinity;
        for (let i = 1; i < positions.length; i++) {
            const d = positions[i].time - positions[i - 1].time;
            if (d > 0 && d < gap) gap = d;
        }
        const tolerance = Math.max(0.5, Number.isFinite(gap) ? gap / 2 : 0);
        let best = null;
        for (const p of positions) {
            const d = Math.abs(p.time - time);
            if (d <= tolerance && (!best || d < Math.abs(best.time - time))) best = p;
        }
        return best;
    }

    _drawTrackSuggestions(ctx, tracker) {
        const pending = this._pendingTracks();
        if (!ctx || !pending.length || !tracker.videoContentRect) return;
        const content = tracker.videoContentRect();
        if (!content) return;
        const time = tracker.video ? tracker.video.currentTime : 0;
        pending.forEach(s => {
            const p = VisualAIAssistantManager.trackPositionAt(s.data.positions, time);
            if (!p) return;
            const color = this._getLabelColor(s.data.label);
            const x = content.left + p.bbox.x * content.width;
            const y = content.top + p.bbox.y * content.height;
            ctx.save();
            if (ctx.setLineDash) ctx.setLineDash([6, 4]);
            ctx.strokeStyle = color;
            ctx.lineWidth = 2;
            ctx.strokeRect(x, y, p.bbox.width * content.width, p.bbox.height * content.height);
            if (ctx.setLineDash) ctx.setLineDash([]);
            ctx.fillStyle = color;
            ctx.font = '12px sans-serif';
            ctx.fillText(`${s.data.label} (suggested)`, x + 2, Math.max(12, y - 4));
            ctx.restore();
        });
    }

    /**
     * Render detection suggestions on the canvas.
     * @param {Array} detections - Array of detection objects
     */
    _renderDetections(detections) {
        if (!this.annotationManager?.canvas) {
            console.warn('[VisualAI] No canvas available for rendering detections');
            return;
        }

        const canvas = this.annotationManager.canvas;
        const image = this.annotationManager.image;

        if (!image) {
            console.warn('[VisualAI] No image loaded');
            return;
        }

        // Get image dimensions for denormalization
        const imgWidth = image.width * image.scaleX;
        const imgHeight = image.height * image.scaleY;
        const imgLeft = image.left;
        const imgTop = image.top;

        detections.forEach((detection, index) => {
            const suggestionId = `suggestion_${Date.now()}_${index}`;
            // Reported at render, not at request: the latency that matters is
            // how long the annotator looked at the suggestion, and the model's
            // own inference time is not part of that.
            this._telemetry('ai_suggest', {
                shape: 'bbox',
                meta: { sid: suggestionId, src: 'detection' },
            });

            // Denormalize bbox coordinates
            const bbox = detection.bbox;
            const left = imgLeft + bbox.x * imgWidth;
            const top = imgTop + bbox.y * imgHeight;
            const width = bbox.width * imgWidth;
            const height = bbox.height * imgHeight;

            // Get color for this label
            const color = this._getLabelColor(detection.label);

            // Create suggestion rectangle - EDITABLE so annotators can adjust bounds
            const rect = new fabric.Rect({
                left: left,
                top: top,
                width: width,
                height: height,
                fill: `${color}33`,  // 20% opacity
                stroke: color,
                strokeWidth: 2,
                strokeDashArray: [5, 5],
                selectable: true,  // Allow selection and editing
                evented: true,
                hasControls: true,  // Show resize handles
                hasBorders: true,
                cornerColor: color,
                cornerStyle: 'circle',
                cornerSize: 8,
                transparentCorners: false,
                lockRotation: true,  // Don't allow rotation for bboxes
                suggestionId: suggestionId,
                suggestionData: detection,
                isSuggestion: true  // Mark as suggestion for identification
            });

            // Create label text
            const labelText = new fabric.Text(
                `${detection.label} (${Math.round(detection.confidence * 100)}%)`,
                {
                    left: left,
                    top: top - 18,
                    fontSize: 12,
                    fill: 'white',
                    backgroundColor: color,
                    padding: 3,
                    selectable: false,
                    evented: false,
                    suggestionId: suggestionId
                }
            );

            // Update label position when rect is moved/scaled
            rect.on('moving', () => {
                labelText.set({
                    left: rect.left,
                    top: rect.top - 18
                });
                canvas.renderAll();
            });

            rect.on('scaling', () => {
                labelText.set({
                    left: rect.left * rect.scaleX,
                    top: rect.top * rect.scaleY - 18
                });
            });

            rect.on('modified', () => {
                // Update the suggestion data with new bounds
                const newBounds = {
                    x: (rect.left - imgLeft) / imgWidth,
                    y: (rect.top - imgTop) / imgHeight,
                    width: (rect.width * rect.scaleX) / imgWidth,
                    height: (rect.height * rect.scaleY) / imgHeight
                };
                rect.suggestionData = {
                    ...rect.suggestionData,
                    bbox: newBounds,
                    modified: true
                };
                // Update label position
                labelText.set({
                    left: rect.left,
                    top: rect.top - 18
                });
                canvas.renderAll();
                console.log('[VisualAI] Suggestion modified:', suggestionId, newBounds);
            });

            // Add to canvas
            canvas.add(rect, labelText);

            // Store references
            this.suggestions.push({
                id: suggestionId,
                type: 'detection',
                data: detection
            });
            this.suggestionObjects.set(suggestionId, [rect, labelText]);

            // Add click handler for accept/reject
            rect.on('mousedown', (e) => {
                if (e.e.button === 2) { // Right click to reject
                    this.rejectSuggestion(suggestionId);
                } else if (e.e.detail === 2) { // Double click to accept
                    this.acceptSuggestion(suggestionId);
                }
            });
        });

        canvas.renderAll();
    }

    /**
     * Render video segment suggestions on the timeline.
     * @param {Array} segments - Array of segment objects
     */
    _renderVideoSegments(segments) {
        if (!this.annotationManager?.peaks) {
            console.warn('[VisualAI] No Peaks.js instance for rendering segments');
            return;
        }

        const peaks = this.annotationManager.peaks;

        segments.forEach((segment, index) => {
            const suggestionId = `suggestion_segment_${Date.now()}_${index}`;
            const color = this._getLabelColor(segment.suggested_label);

            // Add segment to Peaks.js
            peaks.segments.add({
                id: suggestionId,
                startTime: segment.start_time,
                endTime: segment.end_time,
                labelText: `${segment.suggested_label} (${Math.round(segment.confidence * 100)}%)`,
                color: color + '99',  // Semi-transparent
                editable: false
            });

            this.suggestions.push({
                id: suggestionId,
                type: 'segment',
                data: segment
            });
        });
    }

    /**
     * Render keyframe suggestions on the timeline.
     * @param {Array} keyframes - Array of keyframe objects
     */
    _renderKeyframes(keyframes) {
        if (!this.annotationManager?.peaks) {
            console.warn('[VisualAI] No Peaks.js instance for rendering keyframes');
            return;
        }

        const peaks = this.annotationManager.peaks;

        keyframes.forEach((keyframe, index) => {
            const suggestionId = `suggestion_keyframe_${Date.now()}_${index}`;
            const color = this._getLabelColor(keyframe.suggested_label);

            peaks.points.add({
                id: suggestionId,
                time: keyframe.timestamp,
                labelText: keyframe.suggested_label,
                color: color,
                editable: false
            });

            this.suggestions.push({
                id: suggestionId,
                type: 'keyframe',
                data: keyframe
            });
        });
    }

    /**
     * Show a hint in the tooltip container.
     * @param {Object} hintData - Hint response data
     */
    _showHint(hintData) {
        if (!this.tooltipContainer) return;

        this.tooltipContainer.innerHTML = `
            <button class="close-btn">&times;</button>
            <div class="hint-text">
                <strong>Hint:</strong> ${aiTextToSafeHtml(hintData.hint)}
                ${hintData.suggestive_choice ? `<br><em>Focus: ${aiTextToSafeHtml(hintData.suggestive_choice)}</em>` : ''}
            </div>
        `;
        this.tooltipContainer.style.display = 'block';
    }

    /**
     * Show classification result.
     * @param {Object} result - Classification result
     */
    _showClassificationResult(result) {
        if (!this.tooltipContainer) return;

        this.tooltipContainer.innerHTML = `
            <button class="close-btn">&times;</button>
            <div class="hint-text">
                <strong>Suggested Label:</strong> ${aiTextToSafeHtml(result.suggested_label)}
                (${Math.round(result.confidence * 100)}% confidence)
                ${result.reasoning ? `<br><em>Reasoning: ${aiTextToSafeHtml(result.reasoning)}</em>` : ''}
            </div>
        `;
        this.tooltipContainer.style.display = 'block';
    }

    /**
     * Accept a single suggestion.
     * @param {string} suggestionId - ID of the suggestion to accept
     */
    acceptSuggestion(suggestionId) {
        const suggestion = this.suggestions.find(s => s.id === suggestionId);
        if (!suggestion) return;

        if (suggestion.type === 'track' && !this._trackingManager()) {
            // Leave it pending: there is no tracker to put it in.
            this._showError('Suggested tracks can only be accepted in tracking mode.');
            return;
        }

        this._telemetry('ai_accept', {
            shape: suggestion.type === 'detection' ? 'bbox'
                : (suggestion.type === 'track' ? 'track' : 'unknown'),
            meta: { sid: suggestionId },
        });

        if (suggestion.type === 'detection') {
            this._convertDetectionToAnnotation(suggestion);
        } else if (suggestion.type === 'segment') {
            this._convertSegmentToAnnotation(suggestion);
        } else if (suggestion.type === 'keyframe') {
            this._convertKeyframeToAnnotation(suggestion);
        } else if (suggestion.type === 'track') {
            this._convertTrackToAnnotation(suggestion);
        }

        this._removeSuggestionVisual(suggestionId);
        this.suggestions = this.suggestions.filter(s => s.id !== suggestionId);
        this._afterTrackDecision(suggestion);
        this._updateSuggestionControls();
    }

    /** Refresh the track list and the canvas once a track is decided. */
    _afterTrackDecision(suggestion) {
        if (!suggestion || suggestion.type !== 'track') return;
        this._showTrackSuggestionList(false);
        this._redrawTracking();
    }

    /**
     * Reject a single suggestion.
     * @param {string} suggestionId - ID of the suggestion to reject
     */
    rejectSuggestion(suggestionId) {
        // Only report a rejection of something that was actually offered, so
        // clearSuggestions() on an empty list cannot deflate the accept rate.
        const suggestion = this.suggestions.find(s => s.id === suggestionId);
        if (suggestion) {
            this._telemetry('ai_reject', { meta: { sid: suggestionId } });
        }
        this._removeSuggestionVisual(suggestionId);
        this.suggestions = this.suggestions.filter(s => s.id !== suggestionId);
        this._afterTrackDecision(suggestion);
        this._updateSuggestionControls();
    }

    /**
     * Report one interaction to the telemetry tracker, if it is loaded.
     *
     * Scoped to the annotation manager's schema so the suggestion and the shape
     * it becomes land in the same session; an assistant with no manager
     * attached has nothing to attribute the event to and reports nothing.
     */
    _telemetry(action, detail) {
        if (typeof window.recordAnnotationTelemetry !== 'function') return;
        const schema = this.annotationManager
            && this.annotationManager.config
            && this.annotationManager.config.schemaName;
        if (!schema) return;
        window.recordAnnotationTelemetry(schema, action, detail || {});
    }

    /**
     * Accept all suggestions.
     */
    acceptAllSuggestions() {
        const suggestionsToAccept = [...this.suggestions];
        suggestionsToAccept.forEach(s => this.acceptSuggestion(s.id));
    }

    /**
     * Clear all suggestions.
     */
    clearSuggestions() {
        const hadTracks = this._pendingTracks().length > 0;
        this.suggestions.forEach(s => this._removeSuggestionVisual(s.id));
        this.suggestions = [];
        if (hadTracks) this._afterTrackDecision({ type: 'track' });
        this._updateSuggestionControls();
    }

    /**
     * Convert a detection suggestion to a permanent annotation.
     * @param {Object} suggestion - The suggestion to convert
     */
    _convertDetectionToAnnotation(suggestion) {
        if (!this.annotationManager?.addAnnotation) {
            console.warn('[VisualAI] Cannot convert detection - no addAnnotation method');
            return;
        }

        // Get the potentially modified detection data from the canvas object
        const objects = this.suggestionObjects.get(suggestion.id);
        let detection = suggestion.data;

        if (objects && objects[0] && objects[0].suggestionData) {
            // Use the modified data from the canvas rect if available
            detection = objects[0].suggestionData;
            console.log('[VisualAI] Using modified detection data:', detection);
        }

        const color = this._getLabelColor(detection.label);
        this.annotationManager.setLabel(detection.label, color);

        // `detection.bbox` is already normalized to [0, 1]: the server returns
        // normalized boxes (see VisualDetectionFormat) and the 'modified'
        // handler in _renderDetections re-normalizes after any user edit. The
        // client contract wants that under `coordinates`, not `bbox` — passing
        // `bbox` was one of the two reasons accepting a detection did nothing.
        const added = this.annotationManager.addAnnotation({
            type: 'bbox',
            label: detection.label,
            color: color,
            coordinates: {
                x: detection.bbox.x,
                y: detection.bbox.y,
                width: detection.bbox.width,
                height: detection.bbox.height
            },
            // Provenance travels with the shape. Without it an accepted
            // detection and a hand-drawn box export identically, so a study
            // that pre-labels with a detector cannot report its own acceptance
            // rate from its own data.
            source: 'ai',
            ai_model: this.lastModel || '',
            confidence: (detection.confidence !== undefined
                         && detection.confidence !== null)
                ? detection.confidence : undefined
        });

        if (!added) {
            console.warn('[VisualAI] Detection was rejected by addAnnotation:', detection);
        }
    }

    /**
     * Convert a segment suggestion to a permanent annotation.
     * @param {Object} suggestion - The suggestion to convert
     */
    _convertSegmentToAnnotation(suggestion) {
        if (!this.annotationManager?.createSegment) {
            console.warn('[VisualAI] Cannot convert segment - no createSegment method');
            return;
        }

        const segment = suggestion.data;
        this.annotationManager.setActiveLabel(
            segment.suggested_label,
            this._getLabelColor(segment.suggested_label)
        );
        this.annotationManager.createSegment(
            segment.start_time,
            segment.end_time,
            segment.suggested_label
        );
    }

    /**
     * Add a suggested track to the tracker as a new track.
     *
     * Keyframes are written with `bboxNorm` and no `bbox`, the shape model
     * prelabels use (potato/training/tracking.py): the tracker puts them in
     * its own canvas pixels when it draws (_fillCanvasBoxes). Each is marked
     * `source: 'ai'` with the model, like an accepted detection.
     *
     * @param {Object} suggestion - A suggestion of type 'track'
     * @returns {string|null} the new track's id
     */
    _convertTrackToAnnotation(suggestion) {
        const tracker = this._trackingManager();
        if (!tracker) return null;
        const data = suggestion.data;
        const color = this._getLabelColor(data.label);
        const trackId = tracker.createTrack(data.label, color);
        const track = tracker.tracks[trackId];
        if (!track) return null;
        const rate = typeof tracker._frameRate === 'function' ? tracker._frameRate() : 30;
        data.positions.forEach(p => {
            const frame = Math.round(p.time * rate);
            const keyframe = {
                frame: frame,
                time: frame / rate,
                type: 'bbox',
                bboxNorm: {
                    x: p.bbox.x, y: p.bbox.y,
                    width: p.bbox.width, height: p.bbox.height,
                },
                source: 'ai',
                ai_model: data.model || '',
            };
            if (p.confidence !== null && p.confidence !== undefined) {
                keyframe.confidence = p.confidence;
            }
            track.keyframes[frame] = keyframe;
        });
        if (typeof tracker._updateTrackRange === 'function') tracker._updateTrackRange(track);
        if (typeof tracker._renderTrackPanel === 'function') tracker._renderTrackPanel();
        tracker.renderOverlay();
        if (typeof tracker._changed === 'function') tracker._changed();
        return trackId;
    }

    /**
     * Convert a keyframe suggestion to a permanent annotation.
     * @param {Object} suggestion - The suggestion to convert
     */
    _convertKeyframeToAnnotation(suggestion) {
        if (!this.annotationManager?.markKeyframe) {
            console.warn('[VisualAI] Cannot convert keyframe - no markKeyframe method');
            return;
        }

        const keyframe = suggestion.data;
        this.annotationManager.markKeyframe(
            keyframe.suggested_label,
            keyframe.timestamp
        );
    }

    /**
     * Remove the visual representation of a suggestion.
     * @param {string} suggestionId - ID of the suggestion
     */
    _removeSuggestionVisual(suggestionId) {
        const objects = this.suggestionObjects.get(suggestionId);

        if (objects && this.annotationManager?.canvas) {
            objects.forEach(obj => {
                this.annotationManager.canvas.remove(obj);
            });
            this.annotationManager.canvas.renderAll();
        }

        // For video segments/keyframes
        if (this.annotationManager?.peaks) {
            try {
                this.annotationManager.peaks.segments.removeById(suggestionId);
            } catch (e) { /* ignore */ }
            try {
                this.annotationManager.peaks.points.removeById(suggestionId);
            } catch (e) { /* ignore */ }
        }

        this.suggestionObjects.delete(suggestionId);
    }

    /**
     * Get color for a label.
     * @param {string} label - The label name
     * @returns {string} Hex color
     */
    _getLabelColor(label) {
        // Try to get color from annotation manager
        if (this.annotationManager?.config?.labels) {
            const labelConfig = this.annotationManager.config.labels.find(
                l => (typeof l === 'string' ? l : l.name) === label
            );
            if (labelConfig?.color) return labelConfig.color;
        }

        // Default colors
        const colors = [
            '#FF6B6B', '#4ECDC4', '#45B7D1', '#96CEB4',
            '#FFEAA7', '#DDA0DD', '#98D8C8', '#F7DC6F'
        ];
        const hash = label.split('').reduce((acc, char) => acc + char.charCodeAt(0), 0);
        return colors[hash % colors.length];
    }

    /**
     * Update the suggestion controls visibility.
     */
    _updateSuggestionControls() {
        if (!this.toolbar) return;

        const controls = this.toolbar.querySelector('.ai-suggestion-controls');
        const count = this.toolbar.querySelector('.suggestion-count');

        if (this.suggestions.length > 0) {
            controls.style.display = 'flex';
            count.textContent = `${this.suggestions.length} suggestion${this.suggestions.length !== 1 ? 's' : ''}`;
        } else {
            controls.style.display = 'none';
        }
        this._syncToolbarVisibility();
    }

    /**
     * Show/hide loading indicator.
     * @param {boolean} show - Whether to show the indicator
     */
    _showLoading(show) {
        if (!this.toolbar) return;

        const indicator = this.toolbar.querySelector('.ai-loading-indicator');
        const buttons = this.toolbar.querySelectorAll('.ai-btn');

        indicator.style.display = show ? 'flex' : 'none';
        this._syncToolbarVisibility();
        buttons.forEach(btn => {
            if (!btn.closest('.ai-suggestion-controls')) {
                btn.disabled = show;
            }
        });
    }

    /**
     * Show an error message.
     * @param {string} message - Error message
     */
    _showError(message) {
        if (!this.tooltipContainer) return;

        this.tooltipContainer.innerHTML = `
            <button class="close-btn">&times;</button>
            <div class="hint-text" style="color: light-dark(#dc2626, #e3a1a1);">
                <strong>Error:</strong> ${aiTextToSafeHtml(message)}
            </div>
        `;
        this.tooltipContainer.style.display = 'block';
    }
}

// Export for module systems
if (typeof module !== 'undefined' && module.exports) {
    module.exports = VisualAIAssistantManager;
}
