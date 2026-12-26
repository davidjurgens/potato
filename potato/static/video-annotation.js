/**
 * Video Annotation Manager
 *
 * Provides video annotation capabilities using Peaks.js for timeline visualization.
 * Supports temporal segments, frame classification, keyframe marking, and object tracking.
 *
 * Features:
 * - Timeline visualization with Peaks.js (uses video's audio track)
 * - Video preview with frame counter and timecode
 * - Segment creation and management
 * - Frame-by-frame navigation
 * - Playback speed control (0.1x to 2.0x)
 * - Keyframe marking
 * - Frame classification
 * - Keyboard shortcuts
 */

// Debug logging utility - respects the debug setting from server config
function videoDebugLog(...args) {
    if (window.config && window.config.debug) {
        console.log(...args);
    }
}

class VideoAnnotationManager {
    /** Scripts written without spaces: [first, last, words per letter]. */
    static UNSPACED_WEIGHTS = [
        [0x3040, 0x30FF, 0.5], [0x31F0, 0x31FF, 0.5], [0x3400, 0x4DBF, 0.5],
        [0x4E00, 0x9FFF, 0.5], [0xF900, 0xFAFF, 0.5], [0xFF66, 0xFF9F, 0.5],
        [0x20000, 0x2FA1F, 0.5],
        [0x0E00, 0x0EFF, 1 / 3], [0x1000, 0x109F, 1 / 3], [0x1780, 0x17FF, 1 / 3],
    ];

    /**
     * Create a VideoAnnotationManager instance.
     *
     * @param {Object} options - Configuration options
     * @param {HTMLElement} options.container - Container element
     * @param {string} options.videoId - ID of video element
     * @param {string} options.zoomviewId - ID of timeline container element
     * @param {string} options.overviewId - ID of overview container element
     * @param {string} options.inputId - ID of hidden input for data storage
     * @param {string} options.annotationListId - ID of annotation list container
     * @param {string} options.questionsId - ID of segment questions panel
     * @param {string} options.trackingCanvasId - ID of tracking canvas overlay
     * @param {Object} options.config - Schema configuration
     */
    constructor(options) {
        this.container = options.container;
        this.videoId = options.videoId;
        this.zoomviewId = options.zoomviewId;
        this.overviewId = options.overviewId;
        this.inputId = options.inputId;
        this.annotationListId = options.annotationListId;
        this.questionsId = options.questionsId;
        this.trackingCanvasId = options.trackingCanvasId;
        this.config = options.config || {};

        // State
        this.peaks = null;
        this.segments = [];
        this.keyframes = [];
        this.frameAnnotations = {};
        this.trackingData = {};
        this.activeAnnotationId = null;
        this.activeLabel = null;
        this.activeLabelColor = null;
        this.isPlaying = false;
        this.annotationCounter = 0;
        // Ids unique to this page (see audio-annotation.js): the counter
        // restarts at 1 on every load.
        this.idNonce = Math.random().toString(36).slice(2, 8);

        // Video metadata
        this.videoMetadata = {
            duration: 0,
            fps: this.config.videoFps || 30,
            width: 0,
            height: 0,
            frameCount: 0
        };

        // Selection for segment creation
        this.selectionStart = null;
        this.selectionEnd = null;

        // DOM elements
        this.videoEl = document.getElementById(this.videoId);
        this.zoomviewEl = document.getElementById(this.zoomviewId);
        this.overviewEl = document.getElementById(this.overviewId);
        this.inputEl = document.getElementById(this.inputId);
        this.annotationListEl = document.getElementById(this.annotationListId);
        this.questionsEl = document.getElementById(this.questionsId);
        this.trackingCanvas = document.getElementById(this.trackingCanvasId);

        // point_marks: frame classifications and keyframes are placed by a
        // click on the picture. Built before the tracker so its mousedown
        // listener runs first and can keep an armed click from the tracker.
        this.pointMarks = (this.config.pointMarks && this.trackingCanvas && this.videoEl)
            ? new VideoPointMarks({ manager: this, canvas: this.trackingCanvas,
                                    video: this.videoEl })
            : null;

        // Debug: Log input element state at construction time
        console.log('[VideoAnnotation] Constructor - inputId:', this.inputId);
        console.log('[VideoAnnotation] Constructor - inputEl found:', !!this.inputEl);
        if (this.inputEl) {
            console.log('[VideoAnnotation] Constructor - inputEl.value length:', this.inputEl.value ? this.inputEl.value.length : 0);
            if (this.inputEl.value) {
                console.log('[VideoAnnotation] Constructor - inputEl.value (first 100 chars):', this.inputEl.value.substring(0, 100));
            }

            // Check for browser-cached values that should be cleared
            // Browser form restoration can restore old values from previous page loads
            // We detect this by checking if the input has data-server-set="true" attribute
            // If not set, the value might be from browser caching
            if (this.inputEl.value && !this.inputEl.dataset.serverSet) {
                console.log('[VideoAnnotation] WARNING: Found value in hidden input without server-set flag, might be browser-cached. Value will be validated after video loads.');
                // Store the cached value temporarily - we'll validate it after video metadata loads
                this._cachedInputValue = this.inputEl.value;
                // Clear the input for now
                this.inputEl.value = '';
            }
        }

        // Bind methods
        this._onSegmentClick = this._onSegmentClick.bind(this);
        this._onSegmentDragEnd = this._onSegmentDragEnd.bind(this);
        this._handleKeydown = this._handleKeydown.bind(this);
        this._onVideoTimeUpdate = this._onVideoTimeUpdate.bind(this);

        // Set up keyboard shortcuts
        this._setupKeyboardShortcuts();

        videoDebugLog('VideoAnnotationManager initialized:', this.config.schemaName);
    }

    /**
     * Load video and initialize Peaks.js
     *
     * @param {string} videoUrl - URL of the video file
     * @param {string} [waveformUrl] - URL of pre-computed waveform data (optional)
     */
    async loadVideo(videoUrl, waveformUrl = null) {
        videoDebugLog('Loading video:', videoUrl);

        // Set video source
        this.videoEl.src = videoUrl;

        // Wait for video metadata
        try {
            await this._waitForVideoMetadata();
        } catch (error) {
            console.error('[VideoAnnotation] Failed to load video metadata:', error);
            return;
        }

        // Always set up basic video event listeners (even if Peaks.js fails)
        this._setupVideoEventListeners();
        this._updateTimeDisplay();
        this._updateFrameDisplay();

        // Peaks.js's UMD bundle exports lowercase 'peaks'; alias to uppercase
        // 'Peaks' if needed (matches audio-annotation.js). Do this here so the
        // check below is robust regardless of script load order.
        if (typeof Peaks === 'undefined' && typeof peaks !== 'undefined') {
            window.Peaks = peaks;
        }

        // Check if Peaks.js is available
        if (typeof Peaks === 'undefined') {
            console.warn('[VideoAnnotation] Peaks.js not available - video will play without timeline visualization');
            // Hide timeline containers since they won't work
            if (this.zoomviewEl) this.zoomviewEl.style.display = 'none';
            if (this.overviewEl) this.overviewEl.style.display = 'none';
            // Still load existing annotations even without Peaks.js
            this._loadExistingAnnotations();
            return;
        }

        // Determine waveform source (from video's audio track)
        const waveformSource = waveformUrl
            ? { dataUri: { arraybuffer: waveformUrl } }
            : { webAudio: { audioContext: new (window.AudioContext || window.webkitAudioContext)() } };

        // Peaks.js options - using video element as media source
        const peaksOptions = {
            containers: {
                zoomview: this.zoomviewEl,
                overview: this.overviewEl
            },
            mediaElement: this.videoEl, // Peaks.js supports video elements!
            keyboard: false, // We handle our own keyboard shortcuts
            logger: console.error.bind(console),
            zoomLevels: [256, 512, 1024, 2048, 4096],
            ...waveformSource,
            // segments must be an array (empty initially, added later); the
            // marker/overlay styling goes under segmentOptions (matching audio).
            segments: [],
            segmentOptions: {
                markers: true,
                overlay: true,
                startMarkerColor: '#4a90d9',
                endMarkerColor: '#4a90d9',
                waveformColor: 'rgba(74, 144, 217, 0.4)'
            },
            zoomview: {
                container: this.zoomviewEl,
                waveformColor: 'rgba(74, 144, 217, 0.7)',
                playedWaveformColor: 'rgba(74, 144, 217, 1.0)',
                axisGridlineColor: '#ccc',
                axisLabelColor: '#666',
                fontFamily: 'inherit',
                fontSize: 11,
                fontStyle: 'normal'
            },
            overview: {
                container: this.overviewEl,
                waveformColor: 'rgba(74, 144, 217, 0.5)',
                playedWaveformColor: 'rgba(74, 144, 217, 0.8)',
                highlightColor: 'rgba(255, 255, 255, 0.5)',
                highlightOffset: 1
            }
        };

        try {
            this.peaks = await this._initPeaks(peaksOptions);
            videoDebugLog('Peaks.js initialized successfully for video');

            // Set up Peaks.js-specific event listeners
            this._setupPeaksEventListeners();

            // Right-click-drag range selection on the timeline + overview
            this._setupDragSelection();

            // Load existing annotations if any
            this._loadExistingAnnotations();

            // speech_activity_key: where people are already talking.
            this._drawSpeechLane();

            // Set up tracking canvas if in tracking mode
            if (this.config.mode === 'tracking' || this.config.mode === 'combined') {
                this._setupTrackingCanvas();
            }

        } catch (error) {
            // A video with no audio track is the common case here, and it is
            // not an error: there is no waveform to draw, and everything else
            // on the widget works. Logged at `warn`, in one line that says so.
            // At `console.error` it was indistinguishable from the
            // tiered_annotation initialiser genuinely giving up, and an audit
            // spent time telling them apart.
            const silent = /EncodingError|Unable to decode audio/i.test(
                String(error && error.message || error));
            if (this.zoomviewEl) this.zoomviewEl.style.display = 'none';
            if (this.overviewEl) this.overviewEl.style.display = 'none';
            if (silent) {
                console.warn('[VideoAnnotation] No decodable audio track, so '
                    + 'there is no waveform to draw. The timeline, segments '
                    + 'and playback all still work.');
            } else {
                console.error('[VideoAnnotation] Peaks.js failed to '
                    + 'initialize, so the waveform is unavailable. Video '
                    + 'playback and segments still work:', error);
            }
            // Still restore existing annotations even without a working timeline —
            // otherwise navigating away and back loses saved segments.
            this._loadExistingAnnotations();
        }
    }

    /**
     * Wait for video metadata to load
     */
    _waitForVideoMetadata() {
        return new Promise((resolve, reject) => {
            if (this.videoEl.readyState >= 1) {
                this._extractVideoMetadata();
                resolve();
            } else {
                const onLoadedMetadata = () => {
                    this._extractVideoMetadata();
                    resolve();
                };

                const onError = (e) => {
                    console.error('[VideoAnnotation] Video failed to load:', e);
                    this._showError('Failed to load video. Please check the video URL and ensure it is accessible.');
                    reject(new Error('Video failed to load'));
                };

                this.videoEl.addEventListener('loadedmetadata', onLoadedMetadata, { once: true });
                this.videoEl.addEventListener('error', onError, { once: true });

                // Also handle case where video was already in error state
                if (this.videoEl.error) {
                    onError(this.videoEl.error);
                }
            }
        });
    }

    /**
     * Show error message to user
     */
    _showError(message) {
        const errorDiv = document.createElement('div');
        errorDiv.className = 'video-annotation-error';
        errorDiv.textContent = message;
        this.container.insertBefore(errorDiv, this.container.firstChild);
    }

    /**
     * Extract metadata from video element
     */
    _extractVideoMetadata() {
        this.videoMetadata.duration = this.videoEl.duration;
        this.videoMetadata.width = this.videoEl.videoWidth;
        this.videoMetadata.height = this.videoEl.videoHeight;
        this.videoMetadata.fps = this.config.videoFps || 30;
        this.videoMetadata.frameCount = Math.floor(
            this.videoMetadata.duration * this.videoMetadata.fps
        );
        videoDebugLog('Video metadata:', this.videoMetadata);
    }

    /**
     * Initialize Peaks.js (wrapped in Promise)
     */
    _initPeaks(options) {
        return new Promise((resolve, reject) => {
            Peaks.init(options, (err, peaks) => {
                if (err) {
                    reject(err);
                } else {
                    resolve(peaks);
                }
            });
        });
    }

    /**
     * Set up Peaks.js event listeners
     */
    _setupPeaksEventListeners() {
        if (!this.peaks) return;

        const player = this.peaks.player;
        const view = this.peaks.views.getView('zoomview');

        // Playback events — subscribe on the Peaks instance (this.peaks.on),
        // not this.peaks.player, which has no .on() in this Peaks build.
        this.peaks.on('player.playing', () => {
            this.isPlaying = true;
            this._updatePlayButton();
        });

        this.peaks.on('player.pause', () => {
            this.isPlaying = false;
            this._updatePlayButton();
        });

        this.peaks.on('player.ended', () => {
            this.isPlaying = false;
            this._updatePlayButton();
        });

        this.peaks.on('player.timeupdate', (time) => {
            this._updateTimeDisplay(time);
            this._updateFrameDisplay();
        });

        // Segment events
        this.peaks.on('segments.click', this._onSegmentClick);
        this.peaks.on('segments.dragend', this._onSegmentDragEnd);

        // Point (keyframe/frame annotation) events
        this.peaks.on('points.click', (event) => {
            videoDebugLog('Point clicked:', event.point);
            this._selectAnnotation(event.point.id);
        });

        // Double-click in a gap between speech regions makes a segment that
        // fills the gap (speech_activity_key). Peaks emits view clicks on
        // the instance as `<view>.dblclick`.
        this.peaks.on('zoomview.dblclick', (event) => {
            if (event && typeof event.time === 'number') this._onTimelineDblClick(event.time);
        });

        // Double-click to create segment at position (optional; some Peaks
        // builds don't expose view-level events, so guard against it).
        if (view && typeof view.on === 'function') {
            view.on('dblclick', (event) => {
                const time = event.time;
                if (this.config.mode === 'segment' || this.config.mode === 'combined') {
                    // Create a 5-second segment starting at click position
                    const endTime = Math.min(time + 5, player.getDuration());
                    this.createSegment(time, endTime);
                }
            });
        }
    }

    /**
     * Set up right-click-drag range selection on the zoomview and overview.
     *
     * - Zoomview: precise selection within the visible window, with edge
     *   auto-scroll so a drag can extend past the visible edge.
     * - Overview: coarse selection across the whole clip.
     *
     * Left-click stays with Peaks.js for seeking; Peaks' native segment
     * drag/resize continues to edit existing segments. Uses the shared
     * attachPeaksRangeSelection helper (peaks-range-select.js).
     */
    _setupDragSelection() {
        if (!this.peaks) return;
        if (typeof window.attachPeaksRangeSelection !== 'function') {
            console.warn('peaks-range-select.js not loaded; drag selection unavailable');
            return;
        }
        if (this.config.mode && this.config.mode !== 'segment' && this.config.mode !== 'combined') {
            // Only segment/combined modes create time ranges by dragging
            return;
        }

        if (this._rangeSelectDetach) {
            this._rangeSelectDetach.forEach((fn) => { try { fn(); } catch (e) {} });
        }
        this._rangeSelectDetach = [];

        const onCreate = (start, end) => {
            videoDebugLog('Creating segment from right-click drag', { start, end });
            this.createSegment(start, end);
        };

        if (this.zoomviewEl) {
            this._rangeSelectDetach.push(
                window.attachPeaksRangeSelection(this.peaks, this.zoomviewEl, 'zoomview', {
                    onCreate,
                    edgeScroll: true,
                })
            );
        }
        if (this.overviewEl) {
            this._rangeSelectDetach.push(
                window.attachPeaksRangeSelection(this.peaks, this.overviewEl, 'overview', {
                    onCreate,
                    fullDuration: true,
                })
            );
        }
    }

    /**
     * Set up video element event listeners
     */
    _setupVideoEventListeners() {
        this.videoEl.addEventListener('timeupdate', this._onVideoTimeUpdate);
    }

    /**
     * Handle video time update
     */
    _onVideoTimeUpdate() {
        this._updateFrameDisplay();
        if (!this.peaks) {
            this._updateTimeDisplay();   // Peaks' own timeupdate does it otherwise
        }

        // The legacy overlay, only when the tracker never started. With the
        // tracker running this cleared the canvas straight after the tracker
        // drew on it (this listener is added later, so it runs second), and
        // every box and point vanished on the next timeupdate.
        if ((this.config.mode === 'tracking' || this.config.mode === 'combined')
                && !this.trackingManager) {
            this._renderTrackingOverlay();
        }
    }

    // ==================== Frame Navigation ====================

    /**
     * Get current frame number
     */
    getCurrentFrame() {
        // The epsilon is not a rounding preference; it is the whole point.
        //
        // `seekToFrame(n)` sets currentTime = n / fps, and the browser stores
        // that as a float a hair BELOW the exact value: asking for frame 14 of
        // a 12 fps clip gives back 1.166666, and 1.166666 * 12 is 13.999992.
        // A plain floor therefore answers 13 — so seeking to a frame and
        // drawing on it filed the annotation one frame early, every time, for
        // every annotator. Measured in a real browser at frames 14, 26 and 40.
        //
        // Floor is still right for a time in the MIDDLE of a frame, which is
        // where playback leaves it; only the representation error is absorbed.
        // The tolerance is in FRAMES and has to clear the browser's own
        // rounding: currentTime comes back truncated to six decimal places, so
        // the error in frames is fps * 1e-6 — 1.2e-5 at 12 fps, 3e-5 at 30.
        // A thousandth of a frame is far above that and far below any time a
        // seek or playback actually lands on (33 microseconds at 30 fps).
        const fps = this.videoMetadata.fps;
        return Math.floor(this.videoEl.currentTime * fps + 1e-3);
    }

    /**
     * Seek to specific frame
     */
    seekToFrame(frameNumber) {
        const time = frameNumber / this.videoMetadata.fps;
        this.videoEl.currentTime = Math.min(time, this.videoEl.duration);
    }

    /**
     * Step forward one frame
     */
    stepFrameForward() {
        const frameDuration = 1 / this.videoMetadata.fps;
        const newTime = Math.min(
            this.videoEl.currentTime + frameDuration,
            this.videoEl.duration
        );
        this.videoEl.currentTime = newTime;
        this._updateFrameDisplay();
    }

    /**
     * Step backward one frame
     */
    stepFrameBackward() {
        const frameDuration = 1 / this.videoMetadata.fps;
        const newTime = Math.max(
            this.videoEl.currentTime - frameDuration,
            0
        );
        this.videoEl.currentTime = newTime;
        this._updateFrameDisplay();
    }

    // ==================== Playback Controls ====================

    /**
     * Toggle play/pause
     */
    togglePlayPause() {
        if (!this.peaks) return;

        if (this.isPlaying) {
            this.peaks.player.pause();
        } else {
            this.peaks.player.play();
        }
    }

    /**
     * Stop playback
     */
    stop() {
        if (!this.peaks) return;
        this.peaks.player.pause();
        this.peaks.player.seek(0);
    }

    /**
     * Seek relative to current position
     */
    seek(seconds) {
        if (!this.peaks) return;
        const currentTime = this.peaks.player.getCurrentTime();
        const duration = this.peaks.player.getDuration();
        const newTime = Math.max(0, Math.min(currentTime + seconds, duration));
        this.peaks.player.seek(newTime);
    }

    /**
     * Set playback rate
     */
    setPlaybackRate(rate) {
        const clampedRate = Math.max(0.1, Math.min(2.0, rate));
        this.videoEl.playbackRate = clampedRate;
    }

    // ==================== Label Management ====================

    /**
     * Set active label for creating new annotations
     */
    setActiveLabel(label, color) {
        this.activeLabel = label;
        this.activeLabelColor = color;
        videoDebugLog('Active label set:', label, color);
    }

    // ==================== Segment Management ====================

    /**
     * Set segment start time
     */
    setSelectionStart() {
        // Use video element directly if Peaks.js not available
        this.selectionStart = this.peaks
            ? this.peaks.player.getCurrentTime()
            : this.videoEl.currentTime;
        this._showToast(`Segment start: ${this._formatTime(this.selectionStart)}`);
    }

    /**
     * Set segment end time
     */
    setSelectionEnd() {
        // Use video element directly if Peaks.js not available
        this.selectionEnd = this.peaks
            ? this.peaks.player.getCurrentTime()
            : this.videoEl.currentTime;
        this._showToast(`Segment end: ${this._formatTime(this.selectionEnd)}`);
    }

    /**
     * Create segment from selection
     */
    createSegmentFromSelection() {
        if (this.selectionStart === null || this.selectionEnd === null) {
            this._showToast('Please set both start and end times first');
            return;
        }

        const start = Math.min(this.selectionStart, this.selectionEnd);
        const end = Math.max(this.selectionStart, this.selectionEnd);

        if (end - start < 0.1) {
            this._showToast('Segment must be at least 0.1 seconds');
            return;
        }

        this.createSegment(start, end);

        // Clear selection
        this.selectionStart = null;
        this.selectionEnd = null;
    }

    /**
     * Create a new segment
     */
    createSegment(startTime, endTime, label = null, color = null, id = null) {
        // Check max segments
        if (this.config.maxSegments && this.segments.length >= this.config.maxSegments) {
            this._showToast(`Maximum ${this.config.maxSegments} segments allowed`);
            return null;
        }

        const segmentId = id || `segment_${this.idNonce}_${++this.annotationCounter}`;
        const segmentLabel = label || this.activeLabel || 'unlabeled';
        const segmentColor = color || this.activeLabelColor || '#4ECDC4';

        // Add to Peaks.js if available
        if (this.peaks) {
            this.peaks.segments.add({
                id: segmentId,
                startTime: startTime,
                endTime: endTime,
                labelText: segmentLabel,
                color: segmentColor,
                editable: true
            });
        }

        // Track in our list (works with or without Peaks.js)
        const segment = {
            id: segmentId,
            startTime: startTime,
            endTime: endTime,
            startFrame: Math.floor(startTime * (this.videoMetadata.fps || 30)),
            endFrame: Math.floor(endTime * (this.videoMetadata.fps || 30)),
            label: segmentLabel,
            color: segmentColor,
            annotations: {}
        };
        this.segments.push(segment);

        this._updateAnnotationList();
        this._updateSegmentCount();
        this._saveData();

        videoDebugLog('Created segment:', segment);
        return segment;
    }

    /**
     * Hide or show segments by label.
     *
     * The video half of the shared per-class show/hide (see
     * label-visibility.js, which owns the state). A timeline of stacked
     * segments is as unreadable as an image of stacked boxes, and the
     * annotator wants the same affordance in both.
     *
     * Hidden segments are removed from the Peaks *view* only — they stay in
     * `this.segments`, so they are still saved and exported. Hiding a class
     * must never delete work.
     *
     * @param {Set<string>} hidden - Label names to hide
     */
    applyLabelVisibility(hidden) {
        this.hiddenLabels = hidden || new Set();
        if (!this.peaks) {
            this._updateAnnotationList();
            return;
        }

        this.segments.forEach(seg => {
            const shouldHide = this.hiddenLabels.has(seg.label);
            const onTimeline = !!this.peaks.segments.getSegment(seg.id);

            if (shouldHide && onTimeline) {
                this.peaks.segments.removeById(seg.id);
            } else if (!shouldHide && !onTimeline) {
                this.peaks.segments.add({
                    id: seg.id,
                    startTime: seg.startTime,
                    endTime: seg.endTime,
                    labelText: seg.label,
                    color: seg.color,
                    editable: true,
                });
            }
        });

        this._updateAnnotationList();
    }

    /**
     * Delete a segment
     */
    deleteSegment(segmentId) {
        // Remove from Peaks.js if available
        if (this.peaks) {
            this.peaks.segments.removeById(segmentId);
        }

        // Remove from our list
        this.segments = this.segments.filter(s => s.id !== segmentId);

        if (this.activeAnnotationId === segmentId) {
            this.activeAnnotationId = null;
        }

        this._updateAnnotationList();
        this._updateSegmentCount();
        this._saveData();

        videoDebugLog('Deleted segment:', segmentId);
    }

    // ==================== Frame Classification ====================

    /**
     * Classify the current frame
     */
    classifyCurrentFrame(label, color, point = null) {
        if (!label) {
            this._showToast('Please select a label first');
            return;
        }
        // point_marks: the mark is made by the click on the picture, which
        // calls back here with the point. The button and the C key only say
        // so (and, in combined mode, decide what the next click makes).
        if (this.config.pointMarks && !point) {
            if (this.pointMarks) this.pointMarks.prompt('frame');
            return;
        }

        const frame = this.getCurrentFrame();
        const time = this.videoEl.currentTime;
        const entryColor = color || this.activeLabelColor || '#4ECDC4';

        let entry;
        if (point) {
            // One entry per point, keyed by its own id: a frame can hold
            // several points, and `frame` inside the entry says which frame.
            entry = {
                id: `frame_${frame}_${this.idNonce}_${++this.annotationCounter}`,
                frame: frame,
                time: time,
                label: label,
                color: entryColor,
                x: point.xNorm,
                y: point.yNorm,
                timestamp: Date.now()
            };
            this.frameAnnotations[entry.id] = entry;
        } else {
            entry = {
                id: `frame_${frame}`,
                frame: frame,
                time: time,
                label: label,
                color: entryColor,
                timestamp: Date.now()
            };
            this.frameAnnotations[frame] = entry;
        }

        // Add visual marker on timeline
        this._addFrameMarker(frame, label, color, entry.id);

        this._updateAnnotationList();
        this._saveData();
        if (this.pointMarks) this.pointMarks.render();

        this._showToast(point ? `Point "${label}" marked on frame ${frame}`
                              : `Frame ${frame} classified as "${label}"`);
        videoDebugLog('Classified frame:', entry);
        return entry;
    }

    /**
     * Add frame marker on timeline
     */
    _addFrameMarker(frame, label, color, id = null) {
        if (!this.peaks) return;

        const time = frame / this.videoMetadata.fps;
        const pointId = id || `frame_${frame}`;

        // Remove existing marker at this frame if any
        try {
            this.peaks.points.removeById(pointId);
        } catch (e) {
            // Point didn't exist
        }

        this.peaks.points.add({
            id: pointId,
            time: time,
            labelText: label,
            color: color || '#FF6B6B',
            editable: false
        });
    }

    // ==================== Keyframe Marking ====================

    /**
     * Mark current position as keyframe
     */
    markKeyframe(label = null, note = '', point = null) {
        if (this.config.pointMarks && !point) {
            if (this.pointMarks) this.pointMarks.prompt('keyframe');
            return null;
        }
        const frame = this.getCurrentFrame();
        const time = this.videoEl.currentTime;
        const keyframeLabel = label || this.activeLabel || 'keyframe';

        const keyframe = {
            id: `keyframe_${this.idNonce}_${++this.annotationCounter}`,
            frame: frame,
            time: time,
            label: keyframeLabel,
            note: note,
            color: '#FFD700', // Gold for keyframes
            timestamp: Date.now()
        };
        if (point) {
            keyframe.x = point.xNorm;
            keyframe.y = point.yNorm;
        }

        this.keyframes.push(keyframe);

        // Add point marker on timeline. Guarded: with no audio track Peaks
        // does not start, and this threw, so K did nothing on silent video.
        if (this.peaks) {
            this.peaks.points.add({
                id: keyframe.id,
                time: time,
                labelText: `KF: ${keyframeLabel}`,
                color: keyframe.color,
                editable: true
            });
        }

        this._updateAnnotationList();
        this._saveData();
        if (this.pointMarks) this.pointMarks.render();

        this._showToast(`Keyframe marked at frame ${frame}`);
        videoDebugLog('Marked keyframe:', keyframe);
        return keyframe;
    }

    // ==================== Object Tracking ====================

    /**
     * Set up tracking canvas
     */
    _setupTrackingCanvas() {
        if (!this.trackingCanvas) return;

        this.trackingCanvas.style.display = 'block';
        this.trackingCanvas.width = this.videoEl.videoWidth || 640;
        this.trackingCanvas.height = this.videoEl.videoHeight || 360;
    }

    /**
     * Add tracking annotation at current frame
     */
    addTrackingAnnotation(bbox, objectId, label) {
        const frame = this.getCurrentFrame();

        if (!objectId) {
            objectId = `object_${this.idNonce}_${++this.annotationCounter}`;
        }

        if (!this.trackingData[objectId]) {
            this.trackingData[objectId] = {
                id: objectId,
                label: label || this.activeLabel || 'object',
                color: this.activeLabelColor || '#FF6B6B',
                keyframes: {}
            };
        }

        this.trackingData[objectId].keyframes[frame] = {
            frame: frame,
            time: this.videoEl.currentTime,
            bbox: bbox // {x, y, width, height}
        };

        this._renderTrackingOverlay();
        this._updateAnnotationList();
        this._saveData();

        videoDebugLog('Added tracking annotation:', objectId, 'at frame', frame);
    }

    /**
     * Render tracking overlay for current frame
     */
    _renderTrackingOverlay() {
        if (!this.trackingCanvas) return;

        const ctx = this.trackingCanvas.getContext('2d');
        if (!ctx) return;
        ctx.clearRect(0, 0, this.trackingCanvas.width, this.trackingCanvas.height);

        const currentFrame = this.getCurrentFrame();

        // Draw bounding boxes for current frame
        for (const objectId in this.trackingData) {
            const obj = this.trackingData[objectId];
            const kf = obj.keyframes[currentFrame];

            if (kf) {
                ctx.strokeStyle = obj.color || '#FF6B6B';
                ctx.lineWidth = 2;
                ctx.strokeRect(kf.bbox.x, kf.bbox.y, kf.bbox.width, kf.bbox.height);
                ctx.fillStyle = obj.color || '#FF6B6B';
                ctx.font = '12px Arial';
                ctx.fillText(obj.label, kf.bbox.x, kf.bbox.y - 5);
            }
        }
    }

    // ==================== Selection Management ====================

    /**
     * Select an annotation
     */
    _selectAnnotation(annotationId) {
        this.activeAnnotationId = annotationId;
        this._updateAnnotationList();
        this._updateDeleteButton();
        this._showQuestionsPanel(annotationId);
        if (this.pointMarks) this.pointMarks.render();
    }

    /**
     * Show the per-segment question form for the selected segment.
     *
     * `segmentSchemes` reached the browser in the JS config and the string did
     * not appear anywhere in this file: no panel, no placeholder, nothing. The
     * segment was stored with an empty `annotations` object whatever the config
     * asked for. The fields come from the hidden <template> the server renders
     * from `segment_schemes`.
     */
    _showQuestionsPanel(segmentId) {
        if (!this.questionsEl) return;

        const segment = this.segments.find(s => s.id === segmentId);
        if (!segment || !this.config.segmentSchemes || !this.config.segmentSchemes.length) {
            this.questionsEl.style.display = 'none';
            return;
        }

        const contentEl = this.questionsEl.querySelector('.segment-questions-content');
        if (!contentEl) return;

        const header = document.createElement('p');
        header.className = 'segment-questions-header';
        header.textContent = `Annotating: ${segment.label} `
            + `(${this._formatTime(segment.startTime)} - ${this._formatTime(segment.endTime)})`;

        contentEl.innerHTML = '';
        contentEl.appendChild(header);

        // description_fit: how long the description takes to say against
        // how long the gap is, updated as it is typed.
        if (this.config.descriptionFit) {
            const fitLine = document.createElement('p');
            fitLine.className = 'segment-fit-line';
            fitLine.setAttribute('role', 'status');
            fitLine.setAttribute('aria-live', 'polite');
            contentEl.appendChild(fitLine);
        }

        const fields = document.createElement('div');
        fields.className = 'segment-questions-fields';
        contentEl.appendChild(fields);

        const rendered = window.SegmentQuestions && window.SegmentQuestions.render({
            schemaName: this.config.schemaName,
            container: fields,
            segment: segment,
            onChange: () => {
                this._updateFitDisplay(segment);
                this._saveData();
                if (this.config.descriptionFit) this._refreshFitBadge(segment);
            },
        });
        this._updateFitDisplay(segment);

        this.questionsEl.style.display = rendered ? 'block' : 'none';
    }

    /**
     * Delete selected annotation
     */
    deleteSelectedAnnotation() {
        if (!this.activeAnnotationId) {
            this._showToast('No annotation selected');
            return;
        }

        const id = this.activeAnnotationId;

        // Check if it's a segment
        if (id.startsWith('segment_')) {
            this.deleteSegment(id);
        }
        // Check if it's a keyframe
        else if (id.startsWith('keyframe_')) {
            this.keyframes = this.keyframes.filter(k => k.id !== id);
            try {
                this.peaks.points.removeById(id);
            } catch (e) {}
        }
        // Check if it's a frame annotation. Found by its id rather than by
        // parsing a frame number out of it: a point mark is keyed by its own
        // id, and several can share a frame.
        else if (id.startsWith('frame_')) {
            for (const key of Object.keys(this.frameAnnotations)) {
                const entry = this.frameAnnotations[key];
                if ((entry && entry.id === id) || `frame_${key}` === id) {
                    delete this.frameAnnotations[key];
                }
            }
            try {
                this.peaks.points.removeById(id);
            } catch (e) {}
        }

        this.activeAnnotationId = null;
        this._updateAnnotationList();
        this._updateDeleteButton();
        this._saveData();
        if (this.pointMarks) this.pointMarks.render();
    }

    // ==================== Keyboard Shortcuts ====================

    /**
     * Set up keyboard shortcuts
     */
    _setupKeyboardShortcuts() {
        // Use capture phase (third param = true) to intercept events before
        // Chrome's video element can capture them
        document.addEventListener('keydown', this._handleKeydown, true);
    }

    /**
     * Handle keydown events
     */
    _handleKeydown(event) {
        // Don't handle if typing in input/textarea. (Every key, typed text
        // included, used to be logged to the console here.)
        if (event.target.tagName === 'INPUT' || event.target.tagName === 'TEXTAREA') {
            return;
        }

        // Check if this container exists (simplified check - removed offsetParent)
        if (!this.container) {
            return;
        }

        const key = event.key;
        const code = event.code;

        // Handle bracket keys explicitly using both key and code for cross-platform compatibility
        // code is more reliable across different keyboard layouts
        if (key === '[' || code === 'BracketLeft') {
            event.preventDefault();
            this.setSelectionStart();
            return;
        }
        if (key === ']' || code === 'BracketRight') {
            event.preventDefault();
            this.setSelectionEnd();
            return;
        }

        // For other keys, use lowercase comparison
        const keyLower = key.toLowerCase();

        switch (keyLower) {
            case ' ': // Space - Play/Pause
                event.preventDefault();
                this.togglePlayPause();
                break;

            case 'arrowleft':
                event.preventDefault();
                if (event.ctrlKey || event.metaKey) {
                    this.stepFrameBackward();
                } else if (event.shiftKey) {
                    this.seek(-30);
                } else {
                    this.seek(-5);
                }
                break;

            case 'arrowright':
                event.preventDefault();
                if (event.ctrlKey || event.metaKey) {
                    this.stepFrameForward();
                } else if (event.shiftKey) {
                    this.seek(30);
                } else {
                    this.seek(5);
                }
                break;

            case ',': // Frame back
                event.preventDefault();
                this.stepFrameBackward();
                break;

            case '.': // Frame forward
                event.preventDefault();
                this.stepFrameForward();
                break;

            case 'enter':
                event.preventDefault();
                this.createSegmentFromSelection();
                break;

            case 'k': // Mark keyframe
                // Plain k only. Ctrl/Cmd+K sets a TRACKING keyframe in
                // tracking-ui.js, and both handlers are bound to `document`,
                // so an unguarded letter case fires on the modified press too
                // -- one keystroke would mark a keyframe here AND pin a
                // tracking keyframe there.
                if (event.ctrlKey || event.metaKey) break;
                event.preventDefault();
                this.markKeyframe(this.activeLabel);
                break;

            case 'c': // Classify frame
                event.preventDefault();
                this.classifyCurrentFrame(this.activeLabel, this.activeLabelColor);
                break;

            case 'delete':
            case 'backspace':
                event.preventDefault();
                this.deleteSelectedAnnotation();
                break;

            case 'escape':
                // Cancels a frame/keyframe point that C or K armed.
                if (this.pointMarks && this.pointMarks.armed) {
                    this.pointMarks.disarm();
                }
                break;

            case '+':
            case '=':
                event.preventDefault();
                this.zoomIn();
                break;

            case '-':
                event.preventDefault();
                this.zoomOut();
                break;

            case '0':
                event.preventDefault();
                this.zoomToFit();
                break;

            default:
                // Label shortcuts. preventDefault so a label elsewhere on the
                // page bound to the same key does not fire as well.
                if (!event.ctrlKey && !event.metaKey && !event.altKey
                        && this._handleLabelShortcut(keyLower)) {
                    event.preventDefault();
                }
                break;
        }
    }

    /**
     * Handle label shortcut key
     */
    _handleLabelShortcut(key) {
        const labels = this.config.labels || [];
        for (const label of labels) {
            // String(): `key_value: 1` in YAML arrives as a number, and
            // number.toLowerCase() threw on every unhandled key.
            if (label.key_value != null && label.key_value !== ''
                    && String(label.key_value).toLowerCase() === key) {
                this.setActiveLabel(label.name, label.color);
                // Update UI
                const buttons = this.container.querySelectorAll('.label-btn');
                buttons.forEach(btn => {
                    btn.classList.toggle('active', btn.dataset.label === label.name);
                });
                this._showToast(`Selected: ${label.name}`);
                return true;
            }
        }
        return false;
    }

    // ==================== Zoom Controls ====================

    /**
     * Halve or double the visible window, keeping its centre.
     *
     * See the same method in audio-annotation.js for why this is expressed in
     * seconds read back off the view: `view.getZoom()` does not exist in the
     * bundled Peaks build (it is on `peaks.zoom`), so the old
     * `setZoom({scale:'auto'}); view.getZoom()` pair threw on every click and
     * both buttons were dead; and `peaks.zoom.zoomIn()` steps an index the
     * view never updates, so the first press does nothing.
     *
     * @param {number} factor <1 magnifies, >1 widens.
     */
    _zoomByFactor(factor) {
        if (!this.peaks) return;
        const view = this.peaks.views.getView('zoomview');
        if (!view || typeof view.getStartTime !== 'function') return;

        const start = view.getStartTime();
        const current = view.getEndTime() - start;
        if (!isFinite(current) || current <= 0) return;

        const duration = this.peaks.player ? this.peaks.player.getDuration() : 0;
        let next = current * factor;
        if (isFinite(duration) && duration > 0) next = Math.min(next, duration);
        next = Math.max(next, 0.1);
        if (Math.abs(next - current) < 1e-6) return;

        const centre = start + current / 2;
        view.setZoom({ seconds: next });
        if (typeof view.setStartTime === 'function') {
            const span = (isFinite(duration) && duration > 0) ? duration : next;
            const maxStart = Math.max(0, span - next);
            view.setStartTime(Math.min(Math.max(0, centre - next / 2), maxStart));
        }
    }

    zoomIn() {
        this._zoomByFactor(0.5);
    }

    zoomOut() {
        this._zoomByFactor(2);
    }

    zoomToFit() {
        if (!this.peaks) return;
        const view = this.peaks.views.getView('zoomview');
        if (view) {
            view.setZoom({ seconds: 'auto' });
        }
    }

    // ==================== Event Handlers ====================

    _onSegmentClick(event) {
        videoDebugLog('Segment clicked:', event.segment);
        // The speech lane's bands are drawn as Peaks segments, but they are
        // the item's data, not an annotation: nothing to select or delete.
        if (String(event.segment.id).startsWith('speech_')) return;
        // A proposed segment (segment-proposals.js) is not an annotation
        // either; that script turns a click on it into one.
        if (String(event.segment.id).startsWith('proposed_')) return;
        this._selectAnnotation(event.segment.id);
    }

    _onSegmentDragEnd(event) {
        const segment = event.segment;
        const storedSegment = this.segments.find(s => s.id === segment.id);
        if (storedSegment) {
            storedSegment.startTime = segment.startTime;
            storedSegment.endTime = segment.endTime;
            storedSegment.startFrame = Math.floor(segment.startTime * this.videoMetadata.fps);
            storedSegment.endFrame = Math.floor(segment.endTime * this.videoMetadata.fps);
            this._updateAnnotationList();
            this._saveData();
            // The segment's length changed, so its description's fit did.
            if (this.activeAnnotationId === storedSegment.id) this._updateFitDisplay(storedSegment);
        }
    }

    // ==================== UI Updates ====================

    _updatePlayButton() {
        const playBtn = this.container.querySelector('[data-action="play"]');
        if (playBtn) {
            const playIcon = playBtn.querySelector('.play-icon');
            const pauseIcon = playBtn.querySelector('.pause-icon');
            if (playIcon && pauseIcon) {
                playIcon.style.display = this.isPlaying ? 'none' : 'inline';
                pauseIcon.style.display = this.isPlaying ? 'inline' : 'none';
            }
        }
    }

    _updateTimeDisplay(time = null) {
        // Peaks.js does not start on a video with no audio track; the readout
        // then stayed at 0:00 / 0:00. The video element knows both numbers.
        const video = this.videoEl;
        const currentTime = time !== null ? time
            : (this.peaks ? this.peaks.player.getCurrentTime() : (video ? video.currentTime : 0));
        const duration = this.peaks ? this.peaks.player.getDuration()
            : (video && isFinite(video.duration) ? video.duration : 0);

        const currentTimeEl = this.container.querySelector('.current-time');
        const totalTimeEl = this.container.querySelector('.total-time');

        if (currentTimeEl) {
            currentTimeEl.textContent = this._formatTime(currentTime);
        }
        if (totalTimeEl) {
            totalTimeEl.textContent = this._formatTime(duration);
        }
    }

    _updateFrameDisplay() {
        const frame = this.getCurrentFrame();
        const time = this.videoEl.currentTime;

        const frameValueEl = this.container.querySelector('.frame-value');
        const timecodeEl = this.container.querySelector('.timecode');

        if (frameValueEl) {
            frameValueEl.textContent = frame;
        }
        if (timecodeEl) {
            timecodeEl.textContent = this._formatTimecode(time);
        }
    }

    _updateSegmentCount() {
        const countEl = this.container.querySelector('.count-value');
        if (countEl) {
            countEl.textContent = this.segments.length;
        }
    }

    _updateDeleteButton() {
        const deleteBtn = this.container.querySelector('[data-action="delete-segment"]');
        if (deleteBtn) {
            deleteBtn.disabled = !this.activeAnnotationId;
        }
    }

    _updateAnnotationList() {
        if (!this.annotationListEl) return;

        let html = '';

        // Segments
        if (this.segments.length > 0) {
            html += '<div class="annotation-group"><h5>Segments</h5>';
            for (const segment of this.segments) {
                // Keep the list in step with the timeline: a hidden class that
                // still appears in the list is worse than no filter at all,
                // because it reads as "the timeline lost my segment".
                if (this.hiddenLabels && this.hiddenLabels.has(segment.label)) continue;
                const isActive = this.activeAnnotationId === segment.id;
                html += `
                    <div class="annotation-item ${isActive ? 'active' : ''}" data-id="${this._escape(segment.id)}">
                        <span class="annotation-color" style="background-color: ${this._cssColor(segment.color)};"></span>
                        <span class="annotation-label">${this._escape(segment.label)}</span>
                        <span class="annotation-time">${this._formatTime(segment.startTime)} - ${this._formatTime(segment.endTime)}</span>
                        <span class="annotation-frames">(F${Number(segment.startFrame)} - F${Number(segment.endFrame)})</span>
                        ${this._fitBadge(segment)}
                        <button class="annotation-play" data-start="${Number(segment.startTime)}" title="Play">&#9654;</button>
                        <button class="annotation-delete" data-id="${this._escape(segment.id)}" title="Delete">&times;</button>
                    </div>
                `;
            }
            html += '</div>';
        }

        // Keyframes
        if (this.keyframes.length > 0) {
            html += '<div class="annotation-group"><h5>Keyframes</h5>';
            for (const kf of this.keyframes) {
                const isActive = this.activeAnnotationId === kf.id;
                html += `
                    <div class="annotation-item ${isActive ? 'active' : ''}" data-id="${this._escape(kf.id)}">
                        <span class="annotation-color" style="background-color: ${this._cssColor(kf.color)};"></span>
                        <span class="annotation-label">${this._escape(kf.label)}</span>
                        <span class="annotation-time">F${Number(kf.frame)} (${this._formatTime(kf.time)})${this._pointNote(kf)}</span>
                        <button class="annotation-play" data-start="${Number(kf.time)}" title="Jump">&#9654;</button>
                        <button class="annotation-delete" data-id="${this._escape(kf.id)}" title="Delete">&times;</button>
                    </div>
                `;
            }
            html += '</div>';
        }

        // Frame annotations. Ordered by the frame each entry holds: a point
        // mark is keyed by its id, not its frame number.
        const frameEntries = Object.values(this.frameAnnotations)
            .filter(fa => fa && typeof fa === 'object')
            .sort((a, b) => (a.frame - b.frame) || String(a.id).localeCompare(String(b.id)));
        if (frameEntries.length > 0) {
            html += `<div class="annotation-group"><h5>${this.config.pointMarks ? 'Frame Points' : 'Frame Classifications'}</h5>`;
            for (const fa of frameEntries) {
                const isActive = this.activeAnnotationId === fa.id;
                html += `
                    <div class="annotation-item ${isActive ? 'active' : ''}" data-id="${this._escape(fa.id)}">
                        <span class="annotation-color" style="background-color: ${this._cssColor(fa.color)};"></span>
                        <span class="annotation-label">${this._escape(fa.label)}</span>
                        <span class="annotation-time">F${Number(fa.frame)} (${this._formatTime(fa.time)})${this._pointNote(fa)}</span>
                        <button class="annotation-play" data-start="${Number(fa.time)}" title="Jump">&#9654;</button>
                        <button class="annotation-delete" data-id="${this._escape(fa.id)}" title="Delete">&times;</button>
                    </div>
                `;
            }
            html += '</div>';
        }

        if (!html) {
            html = '<p class="no-annotations">No annotations yet. Use [ and ] to mark segment boundaries, then press Enter to create.</p>';
        }

        this.annotationListEl.innerHTML = html;

        // Wire up event listeners
        this.annotationListEl.querySelectorAll('.annotation-item').forEach(item => {
            item.addEventListener('click', (e) => {
                if (!e.target.classList.contains('annotation-play') &&
                    !e.target.classList.contains('annotation-delete')) {
                    this._selectAnnotation(item.dataset.id);
                }
            });
        });

        this.annotationListEl.querySelectorAll('.annotation-play').forEach(btn => {
            btn.addEventListener('click', (e) => {
                e.stopPropagation();
                const time = parseFloat(btn.dataset.start);
                if (this.peaks) {
                    this.peaks.player.seek(time);
                }
            });
        });

        this.annotationListEl.querySelectorAll('.annotation-delete').forEach(btn => {
            btn.addEventListener('click', (e) => {
                e.stopPropagation();
                this.activeAnnotationId = btn.dataset.id;
                this.deleteSelectedAnnotation();
            });
        });
    }

    // ==================== Data Persistence ====================

    _saveData() {
        this._declareCompleteness();
        // Restoring a stored answer writes nothing: the input already holds
        // it, and a rewrite partway through the restore held only part of it.
        if (this._hydrating) return;
        const data = {
            video_metadata: this.videoMetadata,
            segments: this.segments.map(s => ({
                id: s.id,
                start_time: s.startTime,
                end_time: s.endTime,
                start_frame: s.startFrame,
                end_frame: s.endFrame,
                label: s.label,
                annotations: s.annotations || {}
            })),
            frame_annotations: this.frameAnnotations,
            keyframes: this.keyframes,
            tracking: this.trackingData,
            // Object tracks from TrackingUIManager (tracking-ui.js). Before
            // the tracker existed (or when it never loads) the tracks that
            // came with the item are kept, so a save cannot drop them.
            tracks: this.trackingManager ? this.trackingManager.getTrackingData()
                                         : (this.loadedTracks || {}),
            // Relations between two tracks (track-relations.js), without any
            // whose track has been deleted.
            relations: this._liveRelations()
        };

        // Always log save operations for debugging
        console.log('[VideoAnnotation] _saveData called');
        console.log('[VideoAnnotation] inputEl:', this.inputEl);
        console.log('[VideoAnnotation] inputEl id:', this.inputEl ? this.inputEl.id : 'N/A');
        console.log('[VideoAnnotation] segments count:', this.segments.length);

        if (this.inputEl) {
            this.inputEl.value = JSON.stringify(data);
            console.log('[VideoAnnotation] Set input value, length:', this.inputEl.value.length);
            // Assigning `.value` fires nothing; without this the shared
            // autosave in annotation.js cannot see the timeline change and the
            // work reaches the server only when the annotator navigates.
            this.inputEl.dispatchEvent(new Event('change', { bubbles: true }));
        } else {
            console.error('[VideoAnnotation] ERROR: inputEl is null, cannot save data!');
        }

        videoDebugLog('Saved annotation data:', data);
    }


    /**
     * Say what is still missing, in the annotator's terms.
     *
     * `min_segments` reached the browser as `minSegments` and was read by
     * nobody: a scheme declaring `min_segments: 2` was satisfied by one
     * segment, and by the hidden input merely being non-empty. The form-level
     * `data-incomplete-reason` is the contract validateRequiredFields reads
     * for composite widgets (see agent_scorecard), so this is where the count
     * belongs. Unlabelled segments count too -- a segment with no label is a
     * region of time nobody classified.
     */
    _declareCompleteness() {
        const form = this.inputEl && this.inputEl.closest('.annotation-form');
        if (!form) return;
        const need = parseInt(this.config.minSegments, 10) || 0;
        const have = this.segments.length;
        const bits = [];
        if (need && have < need) {
            bits.push(`${have} of ${need} segments marked`);
        }
        const unlabelled = this.segments.filter(s => !s.label).length;
        if (unlabelled) {
            bits.push(`${unlabelled} segment${unlabelled === 1 ? '' : 's'} with no label`);
        }
        // description_fit.block_on_overflow: a description that takes longer
        // to say than its segment lasts holds the item back. Without the
        // flag the overflow is shown on the segment and nothing is blocked.
        const fit = this.config.descriptionFit;
        if (fit && fit.blockOnOverflow) {
            const over = this.segments.filter(s => {
                const f = this._segmentFit(s);
                return f && !f.fits;
            }).length;
            if (over) {
                bits.push(`${over} description${over === 1 ? ' is' : 's are'} too long `
                    + `to say in ${over === 1 ? 'its segment' : 'their segments'}`);
            }
        }
        if (bits.length) form.setAttribute('data-incomplete-reason', bits.join('; '));
        else form.removeAttribute('data-incomplete-reason');
    }

    /**
     * Put the hidden input's answer on screen, replacing whatever is drawn.
     *
     * It used to append: a second call (the stored answer re-read, or a
     * teammate's answer in a live session) drew every segment twice. It also
     * saved partway through: each restored segment went through
     * createSegment -> _saveData, which wrote the input with the segments so
     * far and NO keyframes or frame classifications (those load after the
     * segments), then fired `change`. The autosave then stored that partial
     * answer, so reloading an item with keyframes lost them. Restoring now
     * writes nothing (`_hydrating`): the input keeps the answer it arrived
     * with until a real edit.
     *
     * @param {Object} [options]
     * @param {boolean} [options.trusted] - the value is known to belong to
     *     this item (a live-session apply), so skip the bfcache duration check
     */
    _loadExistingAnnotations(options = {}) {
        this._annotationsLoaded = true;

        // Re-fetch the input element in case it was replaced during page render
        if (!this.inputEl) {
            this.inputEl = document.getElementById(this.inputId);
        }

        let data = null;
        if (this.inputEl && this.inputEl.value) {
            try {
                data = JSON.parse(this.inputEl.value);
            } catch (e) {
                console.warn('[VideoAnnotation] Failed to parse stored annotations:', e);
                return;
            }
        }

        // Validate that the stored data is for this video by checking video
        // metadata. This protects against browser form restoration (bfcache)
        // loading data from a different video.
        if (data && data.video_metadata && !options.trusted) {
            const storedDuration = data.video_metadata.duration;
            const currentDuration = this.videoMetadata.duration;
            // Allow 0.5 second tolerance for floating point differences
            if (Math.abs(storedDuration - currentDuration) > 0.5) {
                console.warn('[VideoAnnotation] Stored duration', storedDuration,
                    'does not match this video\'s', currentDuration,
                    '- browser-cached data from a different video; clearing it.');
                this.inputEl.value = '';
                data = null;
            }
        }

        this._hydrating = true;
        try {
            this._clearAllAnnotations();
            if (data) this._restoreFrom(data);
        } catch (e) {
            console.warn('Failed to load existing annotations:', e);
        } finally {
            this._hydrating = false;
        }

        if (this.activeAnnotationId && !this._hasAnnotation(this.activeAnnotationId)) {
            this.activeAnnotationId = null;
        }
        this._declareCompleteness();
        this._updateAnnotationList();
        this._updateSegmentCount();
        this._updateDeleteButton();
        // The tracker (tracking-ui.js) owns the canvas when it is there, and
        // redrew it when it loaded the tracks; this one would clear its boxes.
        if (!this.trackingManager) this._renderTrackingOverlay();
        if (this.pointMarks) this.pointMarks.render();
        videoDebugLog('Loaded existing annotations:', data);
    }

    /** Drop every segment, keyframe, frame label and track, on screen too. */
    _clearAllAnnotations() {
        if (this.peaks) {
            const drop = (collection, id) => {
                try { collection.removeById(id); } catch (e) { /* not drawn */ }
            };
            this.segments.forEach(s => drop(this.peaks.segments, s.id));
            this.keyframes.forEach(k => drop(this.peaks.points, k.id));
            Object.keys(this.frameAnnotations).forEach(f => {
                const entry = this.frameAnnotations[f];
                drop(this.peaks.points, (entry && entry.id) || `frame_${f}`);
            });
        }
        this.segments = [];
        this.keyframes = [];
        this.frameAnnotations = {};
        this.trackingData = {};
        this.loadedTracks = {};
        if (this.trackingManager) this.trackingManager.loadTrackingData({});
    }

    /** Rebuild the state from one stored answer (state already cleared). */
    _restoreFrom(data) {
        for (const segment of (data.segments || [])) {
            const created = this.createSegment(
                segment.start_time,
                segment.end_time,
                segment.label,
                segment.color || this._labelColor(segment.label),
                segment.id
            );
            // createSegment starts every segment with no answers; the
            // per-segment questions' answers were dropped on every reload.
            if (created && segment.annotations) created.annotations = segment.annotations;
        }

        const frames = data.frame_annotations || {};
        for (const key in frames) {
            const fa = frames[key];
            if (!fa || typeof fa !== 'object') continue;
            this.frameAnnotations[key] = fa;
            const frame = Number.isFinite(fa.frame) ? fa.frame : parseInt(key, 10);
            this._addFrameMarker(frame, fa.label, fa.color, fa.id || `frame_${key}`);
        }

        for (const kf of (data.keyframes || [])) {
            this.keyframes.push(kf);
            if (this.peaks) {
                this.peaks.points.add({
                    id: kf.id,
                    time: kf.time,
                    labelText: `KF: ${kf.label}`,
                    color: kf.color,
                    editable: true
                });
            }
        }

        if (data.tracking && typeof data.tracking === 'object') {
            this.trackingData = data.tracking;
        }
        this.relations = Array.isArray(data.relations) ? data.relations : [];
        if (this.relationsPanel) this.relationsPanel.render();
        // Object tracks, handed to TrackingUIManager when it starts.
        if (data.tracks && typeof data.tracks === 'object') {
            this.loadedTracks = data.tracks;
            if (this.trackingManager) this.trackingManager.loadTrackingData(data.tracks);
        }
    }

    _hasAnnotation(id) {
        return this.segments.some(s => s.id === id)
            || this.keyframes.some(k => k.id === id)
            || Object.values(this.frameAnnotations).some(f => f && f.id === id);
    }

    /**
     * A colour for a style attribute, or ``fallback``.
     *
     * Stored colours arrive in a teammate's answer in a live session, so
     * only plain colour syntax goes into the list's HTML: a hex value, a
     * name, or rgb()/hsl() with numbers in it.
     */
    _cssColor(value, fallback = '#888888') {
        return typeof value === 'string'
            && /^(#[0-9a-fA-F]{3,8}|[a-zA-Z]{1,32}|(rgb|hsl)a?\([0-9.,%\s\/+-]{1,64}\))$/.test(value.trim())
            ? value.trim() : fallback;
    }

    /** Text for HTML: labels can arrive in a teammate's answer. */
    _escape(value) {
        return String(value === undefined || value === null ? '' : value)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    }

    /** " · point" in the list for a mark that carries one. */
    _pointNote(entry) {
        if (!entry || typeof entry.x !== 'number' || typeof entry.y !== 'number') return '';
        return ` · point (${entry.x.toFixed(2)}, ${entry.y.toFixed(2)})`;
    }

    // ==================== Audio description support ====================

    /**
     * English-word equivalents in `text`: each whitespace-separated token is
     * a word, unless it holds letters of a script written without spaces. A
     * Chinese or Japanese character then counts half a word, a Thai, Lao,
     * Khmer or Burmese letter a third, plus one word for any other letters or
     * digits in the token. Combining marks do not count. Same count as
     * schemas/video_annotation.py `spoken_words`.
     */
    static spokenWords(text) {
        const weight = (cp) => {
            for (const [lo, hi, w] of VideoAnnotationManager.UNSPACED_WEIGHTS) {
                if (cp >= lo && cp <= hi) return w;
            }
            return 0;
        };
        let total = 0;
        for (const token of String(text || '').trim().split(/\s+/).filter(Boolean)) {
            let weighted = 0, other = false;
            for (const ch of token) {
                const w = weight(ch.codePointAt(0));
                if (w && /\p{L}/u.test(ch)) weighted += w;
                else if (!w && /[\p{L}\p{N}]/u.test(ch)) other = true;
            }
            total += weighted ? weighted + (other ? 1 : 0) : 1;
        }
        return total;
    }

    /**
     * Speaking time of a description against its segment's length.
     *
     * Words over words-per-second: the rate a describer reads at, 2.5 by
     * default (about 150 words a minute). The server has the same sum in
     * schemas/video_annotation.py `description_fit`.
     */
    static fitOf(text, duration, wordsPerSecond) {
        const spoken = VideoAnnotationManager.spokenWords(text);
        const words = Math.floor(spoken + 0.5);
        const rate = wordsPerSecond > 0 ? wordsPerSecond : 2.5;
        const speaking = spoken / rate;
        const length = Math.max(0, Number(duration) || 0);
        return { words: words, speaking: speaking, duration: length,
                 overflow: Math.max(0, speaking - length), fits: speaking <= length };
    }

    /** The fit of one segment's description, or null with no check set. */
    _segmentFit(segment) {
        const fit = this.config.descriptionFit;
        if (!fit || !segment) return null;
        const text = (segment.annotations || {})[fit.scheme];
        if (typeof text !== 'string' || !text.trim()) return null;
        return VideoAnnotationManager.fitOf(
            text, segment.endTime - segment.startTime, fit.wordsPerSecond);
    }

    /** One line saying how long the description takes against the gap. */
    _fitText(f) {
        const base = `${f.words} word${f.words === 1 ? '' : 's'}, about `
            + `${f.speaking.toFixed(1)} s to say in ${f.duration.toFixed(1)} s`;
        return f.fits ? base : `${base}: ${f.overflow.toFixed(1)} s too long`;
    }

    _fitBadge(segment) {
        const f = this._segmentFit(segment);
        if (!f) return '';
        return `<span class="segment-fit${f.fits ? '' : ' overflow'}" `
            + `title="${this._escape(this._fitText(f))}">`
            + `${f.speaking.toFixed(1)}/${f.duration.toFixed(1)} s${f.fits ? '' : ' (too long)'}</span>`;
    }

    /** Refresh one segment's badge in the annotation list. */
    _refreshFitBadge(segment) {
        if (!this.annotationListEl) return;
        const row = Array.from(this.annotationListEl.querySelectorAll('.annotation-item'))
            .find(el => el.dataset.id === segment.id);
        if (!row) return;
        const old = row.querySelector('.segment-fit');
        const html = this._fitBadge(segment);
        if (old) old.remove();
        if (html) {
            const frames = row.querySelector('.annotation-frames');
            (frames || row.lastElementChild).insertAdjacentHTML('afterend', html);
        }
    }

    /** Refresh the fit line in the open questions panel. */
    _updateFitDisplay(segment) {
        if (!this.questionsEl) return;
        const el = this.questionsEl.querySelector('.segment-fit-line');
        if (!el) return;
        const f = this._segmentFit(segment);
        el.textContent = f ? this._fitText(f) : 'No description yet.';
        el.classList.toggle('overflow', !!(f && !f.fits));
    }

    /**
     * [[start, end], ...] (or [{start, end}, ...]) as sorted, clipped,
     * merged regions in seconds. Anything that is not a pair of numbers with
     * start < end is dropped.
     */
    static parseSpeechRegions(raw, duration) {
        if (typeof raw === 'string') {
            try { raw = JSON.parse(raw); } catch (e) { return []; }
        }
        if (!Array.isArray(raw)) return [];
        const limit = Number.isFinite(duration) && duration > 0 ? duration : Infinity;
        const regions = [];
        for (const entry of raw) {
            let start, end;
            if (Array.isArray(entry)) { start = Number(entry[0]); end = Number(entry[1]); }
            else if (entry && typeof entry === 'object') { start = Number(entry.start); end = Number(entry.end); }
            if (!Number.isFinite(start) || !Number.isFinite(end)) continue;
            start = Math.max(0, start);
            end = Math.min(limit, end);
            if (end > start) regions.push([start, end]);
        }
        regions.sort((a, b) => a[0] - b[0]);
        const merged = [];
        for (const r of regions) {
            const last = merged[merged.length - 1];
            if (last && r[0] <= last[1]) last[1] = Math.max(last[1], r[1]);
            else merged.push([r[0], r[1]]);
        }
        return merged;
    }

    /**
     * The gap between speech regions around `time`, as [start, end], or null
     * when `time` is inside speech. Gaps run to 0 and to `duration` at the
     * ends.
     */
    static speechGapAt(regions, time, duration) {
        let start = 0;
        let end = Number.isFinite(duration) && duration > 0 ? duration : Infinity;
        for (const [s, e] of regions) {
            if (time >= s && time <= e) return null;
            if (e <= time) start = Math.max(start, e);
            if (s >= time) { end = Math.min(end, s); break; }
        }
        return end > start && Number.isFinite(end) ? [start, end] : null;
    }

    /** Draw the item's speech regions as fixed shaded bands on the timeline. */
    _drawSpeechLane() {
        const key = this.config.speechActivityKey;
        if (!key) return;
        const fields = (typeof window !== 'undefined' && window.potatoInstanceFields)
            ? window.potatoInstanceFields() : {};
        const duration = this.peaks ? this.peaks.player.getDuration() : this.videoMetadata.duration;
        this.speechRegions = VideoAnnotationManager.parseSpeechRegions(fields[key], duration);
        const status = this.container.querySelector('.speech-lane-status');
        if (status) {
            status.textContent = this.speechRegions.length ? ''
                : ` (this item has no speech regions under "${key}")`;
        }
        if (!this.peaks) return;
        this.speechRegions.forEach(([start, end], index) => {
            this.peaks.segments.add({
                id: `speech_${index}`,
                startTime: start,
                endTime: end,
                labelText: 'speech',
                color: 'rgba(110, 110, 110, 0.35)',
                borderColor: 'rgba(110, 110, 110, 0.6)',
                editable: false
            });
        });
    }

    /** A double-click on the timeline: fill the gap it landed in. */
    _onTimelineDblClick(time) {
        if (!this.speechRegions || !this.config.speechActivityKey) return null;
        if (this.config.mode !== 'segment' && this.config.mode !== 'combined') return null;
        const duration = this.peaks ? this.peaks.player.getDuration() : this.videoMetadata.duration;
        const gap = VideoAnnotationManager.speechGapAt(this.speechRegions, time, duration);
        if (!gap) {
            this._showToast('That is speech. Double-click a gap between speech.');
            return null;
        }
        if (this.segments.some(s => time >= s.startTime && time <= s.endTime)) {
            return null;   // a segment is already there
        }
        const segment = this.createSegment(gap[0], gap[1]);
        if (segment) this._selectAnnotation(segment.id);
        return segment;
    }

    /** A label's configured colour; segments are saved without one. */
    _labelColor(label) {
        const labels = this.config.labels || [];
        const found = labels.find(l => l && l.name === label);
        return found ? found.color : null;
    }

    /**
     * Show a teammate's answer (live sessions): replace everything drawn
     * with ``value`` (the answer JSON, or null for none) without saving.
     * Before the video has loaded there is nothing drawn yet, and the first
     * load reads the input, so writing the input is enough.
     */
    applyRemoteAnswer(value) {
        if (!this.inputEl) this.inputEl = document.getElementById(this.inputId);
        if (!this.inputEl) return false;
        const json = value || '';
        if (this.inputEl.value !== json) this.inputEl.value = json;
        this._cachedInputValue = null;
        if (!this._annotationsLoaded) return true;
        this._loadExistingAnnotations({ trusted: true });
        return true;
    }

    /**
     * The relations whose subject and object tracks still exist. Deleting a
     * track drops its relations here, and the panel redraws, so a save never
     * names a track the answer no longer has.
     */
    _liveRelations() {
        const relations = this.relations || [];
        if (!relations.length) return relations;
        const tracks = this.trackingManager ? this.trackingManager.getTrackingData()
                                            : (this.loadedTracks || {});
        const live = relations.filter(r => tracks && tracks[r.subject] && tracks[r.object]);
        if (live.length !== relations.length) {
            this.relations = live;
            if (this.relationsPanel) this.relationsPanel.render();
        }
        return live;
    }

    serialize() {
        return {
            video_metadata: this.videoMetadata,
            segments: this.segments,
            frame_annotations: this.frameAnnotations,
            keyframes: this.keyframes,
            tracking: this.trackingData,
            // Object tracks from TrackingUIManager (tracking-ui.js). Before
            // the tracker existed (or when it never loads) the tracks that
            // came with the item are kept, so a save cannot drop them.
            tracks: this.trackingManager ? this.trackingManager.getTrackingData()
                                         : (this.loadedTracks || {}),
            // Relations between two tracks (track-relations.js), without any
            // whose track has been deleted.
            relations: this._liveRelations()
        };
    }

    // ==================== Utility Functions ====================

    _formatTime(seconds) {
        if (!seconds || isNaN(seconds)) return '0:00';
        const mins = Math.floor(seconds / 60);
        const secs = Math.floor(seconds % 60);
        return `${mins}:${secs.toString().padStart(2, '0')}`;
    }

    _formatTimecode(seconds) {
        if (!seconds || isNaN(seconds)) return '00:00:00.000';
        const hours = Math.floor(seconds / 3600);
        const mins = Math.floor((seconds % 3600) / 60);
        const secs = Math.floor(seconds % 60);
        const ms = Math.floor((seconds % 1) * 1000);
        return `${hours.toString().padStart(2, '0')}:${mins.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}.${ms.toString().padStart(3, '0')}`;
    }

    _showToast(message) {
        // Simple toast notification. A new one replaces the last: two in a
        // row (arming a point, then placing it) otherwise drew on top of
        // each other at the same position and neither was readable.
        this.container.querySelectorAll('.video-annotation-toast').forEach(t => t.remove());
        const toast = document.createElement('div');
        toast.className = 'video-annotation-toast';
        toast.setAttribute('role', 'status');
        toast.textContent = message;
        this.container.appendChild(toast);

        setTimeout(() => {
            toast.classList.add('show');
        }, 10);

        setTimeout(() => {
            toast.classList.remove('show');
            setTimeout(() => toast.remove(), 300);
        }, 2000);
    }

    _showError(message) {
        console.error(message);
        const errorEl = document.createElement('div');
        errorEl.className = 'video-annotation-error';
        errorEl.textContent = message;
        this.container.appendChild(errorEl);
    }

    /**
     * Clean up when destroying the manager
     */
    destroy() {
        document.removeEventListener('keydown', this._handleKeydown, true);
        this.videoEl.removeEventListener('timeupdate', this._onVideoTimeUpdate);

        // Detach range-selection (zoomview + overview) window listeners
        if (this._rangeSelectDetach) {
            this._rangeSelectDetach.forEach((fn) => { try { fn(); } catch (e) {} });
            this._rangeSelectDetach = [];
        }

        if (this.peaks) {
            this.peaks.destroy();
            this.peaks = null;
        }
    }
}

/**
 * Points on frames, for `point_marks: true` in frame, keyframe or combined
 * mode.
 *
 * A frame classification or keyframe gains the place on the picture it is
 * about: {x, y}, fractions of the video picture (not of the canvas, which
 * includes letterbox bars and depends on the window). The entries live in the
 * manager's frameAnnotations / keyframes as before; this draws them on the
 * overlay canvas and turns clicks into them.
 *
 * Clicks: in frame or keyframe mode a click on the picture makes a mark with
 * the active label. In combined mode the canvas belongs to the tracker, so C
 * or K (or the toolbar button) arms the next click, and Escape disarms it. A
 * click on an existing point selects it in every mode; Delete removes it.
 *
 * A point is drawn on its own frame and, fading, on the `point_fade_frames`
 * frames either side, so the annotator stepping through can still see what
 * they marked a frame ago.
 */
class VideoPointMarks {
    constructor(options) {
        this.manager = options.manager;
        this.canvas = options.canvas;
        this.video = options.video;
        this.ctx = this.canvas && this.canvas.getContext ? this.canvas.getContext('2d') : null;
        const config = this.manager.config || {};
        this.fadeFrames = Number.isInteger(config.pointFadeFrames) ? config.pointFadeFrames : 5;
        // What a plain click makes. Combined mode has none: its clicks draw
        // tracks unless C or K armed one.
        this.standing = config.mode === 'frame' ? 'frame'
            : config.mode === 'keyframe' ? 'keyframe' : null;
        this.armed = null;

        if (!this.canvas) return;
        this.canvas.style.display = 'block';
        if (this.standing) {
            this.canvas.classList.remove('no-active-track');
            this.canvas.style.pointerEvents = 'auto';
        }
        this._onMouseDown = this._onMouseDown.bind(this);
        this.canvas.addEventListener('mousedown', this._onMouseDown);

        this._syncSize = this._syncSize.bind(this);
        this.render = this.render.bind(this);
        if (this.video && this.video.addEventListener) {
            ['loadedmetadata', 'loadeddata', 'resize'].forEach(name =>
                this.video.addEventListener(name, this._syncSize));
            ['timeupdate', 'seeked'].forEach(name =>
                this.video.addEventListener(name, this.render));
        }
        if (typeof window !== 'undefined' && window.addEventListener) {
            window.addEventListener('resize', this._syncSize);
        }
        setTimeout(this._syncSize, 100);
    }

    /** The backing store matches the canvas's displayed box (see the init script). */
    _syncSize() {
        const c = this.canvas;
        const w = c.clientWidth || (this.video && this.video.clientWidth) || 0;
        const h = c.clientHeight || (this.video && this.video.clientHeight) || 0;
        if (w > 0 && h > 0 && (c.width !== w || c.height !== h)) {
            c.width = w;
            c.height = h;
        }
        this.render();
    }

    /** Where the picture sits in the canvas; the tracker's own measure. */
    contentRect() {
        const T = typeof window !== 'undefined' ? window.TrackingUIManager : null;
        if (T && T.prototype && T.prototype.videoContentRect) {
            return T.prototype.videoContentRect.call({ canvas: this.canvas, video: this.video });
        }
        return null;
    }

    /** What C / K (or their buttons) do when a mark needs a click. */
    prompt(kind) {
        if (this.standing) {
            this.manager._showToast('Click the video where the '
                + (kind === 'keyframe' ? 'keyframe' : 'label') + ' applies.');
            return;
        }
        this.arm(kind);
    }

    arm(kind) {
        this.armed = kind;
        this.canvas.style.pointerEvents = 'auto';
        this.canvas.classList.remove('no-active-track');
        this.canvas.classList.add('point-armed');
        this._markButtons();
        this.manager._showToast(`Click the video to place the ${kind === 'keyframe'
            ? 'keyframe' : 'frame'} point (Esc cancels).`);
    }

    disarm() {
        this.armed = null;
        this.canvas.classList.remove('point-armed');
        this._markButtons();
        const tracker = this.manager.trackingManager;
        if (tracker && tracker._updateCanvasPointerEvents) tracker._updateCanvasPointerEvents();
    }

    _markButtons() {
        const root = this.manager.container;
        if (!root || !root.querySelectorAll) return;
        root.querySelectorAll('.keyframe-btn').forEach(b =>
            b.classList.toggle('armed', this.armed === 'keyframe'));
        root.querySelectorAll('.frame-classify-btn').forEach(b =>
            b.classList.toggle('armed', this.armed === 'frame'));
    }

    /** Every mark that carries a point: {id, kind, frame, x, y, label, color}. */
    marks() {
        const m = this.manager;
        const out = [];
        for (const entry of Object.values(m.frameAnnotations || {})) {
            if (entry && typeof entry.x === 'number' && typeof entry.y === 'number') {
                out.push({ id: entry.id, kind: 'frame', frame: entry.frame, x: entry.x,
                           y: entry.y, label: entry.label, color: entry.color });
            }
        }
        for (const kf of (m.keyframes || [])) {
            if (kf && typeof kf.x === 'number' && typeof kf.y === 'number') {
                out.push({ id: kf.id, kind: 'keyframe', frame: kf.frame, x: kf.x, y: kf.y,
                           label: kf.label,
                           color: (m._labelColor && m._labelColor(kf.label)) || kf.color });
            }
        }
        return out;
    }

    /**
     * How strongly a point `distance` frames from the one showing is drawn:
     * 1 on its own frame, fading to 0 just past `fade` frames away.
     */
    static alphaFor(distance, fade) {
        const d = Math.abs(distance);
        if (d === 0) return 1;
        if (d > fade) return 0;
        return 0.6 * (1 - d / (fade + 1));
    }

    /** Marks drawn at `frame`, each with its alpha and frame distance. */
    visibleAt(frame) {
        return this.marks().map(mark => Object.assign(mark, {
            distance: Math.abs(mark.frame - frame),
            alpha: VideoPointMarks.alphaFor(mark.frame - frame, this.fadeFrames),
        })).filter(mark => mark.alpha > 0);
    }

    /**
     * The drawn mark under canvas point (px, py), or null. Points on the
     * frame showing win over faded neighbours, then the nearest.
     */
    hitTest(px, py, frame) {
        const content = this.contentRect();
        const T = typeof window !== 'undefined' ? window.TrackingUIManager : null;
        if (!content || !T) return null;
        const radius = T.POINT_HIT_RADIUS || 10;
        let best = null;
        for (const mark of this.visibleAt(frame)) {
            const at = T.normToCanvas(content, mark.x, mark.y);
            const d = Math.hypot(at.x - px, at.y - py);
            if (d > radius) continue;
            if (!best || mark.distance < best.distance
                    || (mark.distance === best.distance && d < best.pixels)) {
                best = Object.assign({ pixels: d }, mark);
            }
        }
        return best;
    }

    _canvasCoords(e) {
        const rect = this.canvas.getBoundingClientRect();
        return {
            x: (e.clientX - rect.left) * (this.canvas.width / (rect.width || 1)),
            y: (e.clientY - rect.top) * (this.canvas.height / (rect.height || 1)),
        };
    }

    _onMouseDown(e) {
        const m = this.manager;
        const { x, y } = this._canvasCoords(e);
        const hit = this.hitTest(x, y, m.getCurrentFrame());
        if (hit) {
            // Selecting a point is never a track gesture.
            e.stopImmediatePropagation();
            e.preventDefault();
            m._selectAnnotation(hit.id);
            return;
        }
        const kind = this.armed || this.standing;
        if (!kind) return;   // combined mode, nothing armed: the tracker's click
        e.stopImmediatePropagation();
        e.preventDefault();
        const T = window.TrackingUIManager;
        const norm = T ? T.canvasToNorm(this.contentRect(), x, y) : null;
        if (!norm) {
            m._showToast('Click on the picture itself, not the bars beside it.');
            return;
        }
        if (!m.activeLabel) {
            m._showToast('Please select a label first');
            return;
        }
        if (kind === 'keyframe') m.markKeyframe(m.activeLabel, '', norm);
        else m.classifyCurrentFrame(m.activeLabel, m.activeLabelColor, norm);
        if (this.armed) this.disarm();
    }

    /** Redraw. The tracker clears the canvas when it is there, then calls draw. */
    render() {
        const tracker = this.manager.trackingManager;
        if (tracker && tracker.renderOverlay) {
            tracker.renderOverlay();
            return;
        }
        if (!this.ctx) return;
        this.ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
        this.draw(this.ctx);
    }

    draw(ctx) {
        const T = typeof window !== 'undefined' ? window.TrackingUIManager : null;
        const content = this.contentRect();
        if (!ctx || !T || !content) return;
        const frame = this.manager.getCurrentFrame();
        const selected = this.manager.activeAnnotationId;
        // Faded ones first so the current frame's points sit on top.
        const marks = this.visibleAt(frame).sort((a, b) => b.distance - a.distance);
        for (const mark of marks) {
            const at = T.normToCanvas(content, mark.x, mark.y);
            T.drawPoint(ctx, at.x, at.y, {
                color: mark.color,
                label: mark.distance === 0 ? mark.label : null,
                filled: mark.distance === 0,
                selected: mark.id === selected,
                alpha: mark.alpha,
            });
        }
    }
}

if (typeof window !== 'undefined') {
    window.VideoPointMarks = VideoPointMarks;
}

// Live collaborative sessions: show a teammate's answer without a reload
// (see collab.js applyWidget). collab.js has already written the answer into
// the hidden input; the manager redraws from it without saving.
if (typeof window !== 'undefined') {
    window.potatoCollabWidgets = window.potatoCollabWidgets || {};
    window.potatoCollabWidgets['video_annotation'] = {
        apply(ctx) {
            const sel = (window.CSS && CSS.escape) ? CSS.escape(ctx.schema) : ctx.schema;
            const box = (ctx.form && ctx.form.querySelector('.video-annotation-container'))
                || document.querySelector(`.video-annotation-container[data-schema="${sel}"]`);
            const m = box && box.videoAnnotationManager;
            if (!m || typeof m.applyRemoteAnswer !== 'function') return false;
            return m.applyRemoteAnswer(ctx.value) === true;
        }
    };
}

// Export for use in modules
if (typeof module !== 'undefined' && module.exports) {
    module.exports = VideoAnnotationManager;
    module.exports.VideoPointMarks = VideoPointMarks;
}
