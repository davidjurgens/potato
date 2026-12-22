/**
 * Span Annotation Core - Positioning and Overlay Management
 *
 * This module provides unified text positioning for span annotations.
 */

// Debug logging utility - respects the debug setting from server config
function spanCoreDebugLog(...args) {
    if (window.config && window.config.debug) {
        console.log(...args);
    }
}

function spanCoreDebugWarn(...args) {
    if (window.config && window.config.debug) {
        console.warn(...args);
    }
}

/**
 * Span offsets on the wire are Unicode code point offsets, not UTF-16 units.
 *
 * A DOM Range and `String.length` both count UTF-16 code units, so an emoji --
 * or any other non-BMP character -- costs two. Python counts code points, and
 * every consumer of a stored span slices in Python: the exporter, span IAA,
 * adjudication. Before this conversion existed, one 🔥 in an item shifted every
 * span after it by one per surrogate pair, and the exporter wrote out the
 * shifted text without noticing that `end` had run past the end of the string.
 *
 * The conversion lives at the two boundaries of the DOM offset space rather
 * than at each call site that saves a span: `getOffsetsFromSelection()` hands
 * back code points, and `getPositionsFromOffsets()` takes them. Everything in
 * between -- `overlay.dataset.start`, the save payload, `user_state.json` --
 * is one space, and it is Python's. (`getTextPositions()` needs no conversion:
 * it locates its own range with `indexOf` and ignores the offsets passed to
 * it, so it never leaves the UTF-16 space it measures in.)
 */
function spanTextHasAstral(text) {
    // Surrogate pairs are the only place the two spaces disagree, and almost
    // no corpus has one, so pay for the scan and skip the walk.
    return typeof text === 'string' && /[\uD800-\uDBFF]/.test(text);
}

function spanIsSurrogatePairAt(text, i) {
    const hi = text.charCodeAt(i);
    if (hi < 0xD800 || hi > 0xDBFF || i + 1 >= text.length) return false;
    const lo = text.charCodeAt(i + 1);
    return lo >= 0xDC00 && lo <= 0xDFFF;
}

/** UTF-16 code unit offset -> code point offset, against `text`. */
function spanUtf16ToCodePoint(text, utf16Index) {
    if (!(utf16Index > 0) || !spanTextHasAstral(text)) return utf16Index;
    let i = 0, cp = 0;
    while (i < utf16Index && i < text.length) {
        i += spanIsSurrogatePairAt(text, i) ? 2 : 1;
        cp += 1;
    }
    return cp;
}

/**
 * One rectangle per line of a span, not one per inline box.
 *
 * Range.getClientRects() returns a rect for every inline box the range
 * touches: a span across a <mark> (low-confidence ASR words in
 * audio_dialogue), a server-rendered span wrapper or any inline markup came
 * back as three or four rects on one line, and the overlay drew each as its
 * own padded pill with a seam between them. It also returns the element's
 * own box alongside its text's, which drew twice.
 *
 * Rects are grouped into lines first and only then ordered left to right,
 * so a box that sits to the left of one already seen on its line is still
 * compared with its real neighbour. Boxes that touch or overlap are joined;
 * a gap on a line, and separate lines, stay separate.
 */
function mergeLineRects(rects) {
    const list = Array.from(rects)
        .filter(r => r.width > 0 && r.height > 0)
        .map(r => ({ left: r.left, top: r.top, right: r.right, bottom: r.bottom }))
        .sort((a, b) => (a.top + a.bottom) - (b.top + b.bottom));
    const lines = [];
    for (const r of list) {
        const mid = (r.top + r.bottom) / 2;
        const line = lines.find(l => Math.abs(mid - l.mid)
            < Math.min(r.bottom - r.top, l.height) / 2);
        if (line) line.rects.push(r);
        else lines.push({ mid, height: r.bottom - r.top, rects: [r] });
    }
    const merged = [];
    for (const line of lines) {
        line.rects.sort((a, b) => a.left - b.left);
        let current = null;
        for (const r of line.rects) {
            if (current && r.left <= current.right + 1) {
                current.right = Math.max(current.right, r.right);
                current.top = Math.min(current.top, r.top);
                current.bottom = Math.max(current.bottom, r.bottom);
            } else {
                current = Object.assign({}, r);
                merged.push(current);
            }
        }
    }
    return merged.map(r => ({ left: r.left, top: r.top,
                              width: r.right - r.left, height: r.bottom - r.top }));
}

/** Code point offset -> UTF-16 code unit offset, against `text`. */
function spanCodePointToUtf16(text, cpIndex) {
    if (!(cpIndex > 0) || !spanTextHasAstral(text)) return cpIndex;
    let i = 0, cp = 0;
    while (cp < cpIndex && i < text.length) {
        i += spanIsSurrogatePairAt(text, i) ? 2 : 1;
        cp += 1;
    }
    return i;
}

/** Length of `text` in code points -- what Python's `len()` would return. */
function spanCodePointLength(text) {
    if (!spanTextHasAstral(text)) return text ? text.length : 0;
    let i = 0, cp = 0;
    while (i < text.length) {
        i += spanIsSurrogatePairAt(text, i) ? 2 : 1;
        cp += 1;
    }
    return cp;
}

/**
 * span_units: the units a span scheme snaps to, as sorted [start, end] code
 * point pairs into `text`, or null. `spec` is what the server put in the
 * form's data-span-units (server_utils/span_units.py): "words", a list of
 * [start, end] pairs, or a list of strings found in `text` in order.
 */
function spanResolveUnits(spec, text) {
    if (!spec || typeof text !== 'string' || !text) return null;
    const out = [];
    if (spec === 'words') {
        const re = /[\p{L}\p{N}\p{M}]+(?:['\u2019][\p{L}\p{N}\p{M}]+)*|[^\s\p{L}\p{N}\p{M}]/gu;
        let m;
        while ((m = re.exec(text)) !== null) {
            out.push([spanUtf16ToCodePoint(text, m.index),
                      spanUtf16ToCodePoint(text, m.index + m[0].length)]);
        }
    } else if (Array.isArray(spec)) {
        const length = spanCodePointLength(text);
        let cursor = 0;
        for (const unit of spec) {
            if (typeof unit === 'string') {
                const needle = unit.trim();
                const at = text.indexOf(needle, cursor);
                if (!needle || at < 0) return null;
                out.push([spanUtf16ToCodePoint(text, at),
                          spanUtf16ToCodePoint(text, at + needle.length)]);
                cursor = at + needle.length;
            } else if (Array.isArray(unit) && unit[0] >= 0 && unit[0] < unit[1] && unit[1] <= length) {
                out.push([unit[0], unit[1]]);
            } else {
                return null;
            }
        }
    }
    out.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    return out.length ? out : null;
}

/**
 * Grow [start, end) to cover every unit it touches. A caret (start === end)
 * picks the unit it sits in. Null when it touches none.
 */
function spanSnapToUnits(units, start, end) {
    const hit = units.filter(([s, e]) => (start === end
        ? (s <= start && start < e)
        : (s < end && e > start)));
    if (!hit.length) return null;
    return {
        start: Math.min(...hit.map(u => u[0])),
        end: Math.max(...hit.map(u => u[1])),
    };
}

/** Slice `text` by code point offsets, the way Python's `text[start:end]` does. */
function spanSliceByCodePoints(text, start, end) {
    if (!spanTextHasAstral(text)) return String(text || '').substring(start, end);
    return text.substring(spanCodePointToUtf16(text, start),
                          spanCodePointToUtf16(text, end));
}

if (typeof window !== 'undefined') {
    window.spanUtf16ToCodePoint = spanUtf16ToCodePoint;
    window.spanCodePointToUtf16 = spanCodePointToUtf16;
    window.mergeLineRects = mergeLineRects;
    window.spanCodePointLength = spanCodePointLength;
    window.spanSliceByCodePoints = spanSliceByCodePoints;
}

/**
 * Centralized Z-Index Management
 * All overlay z-index values defined in one place for consistency.
 * Higher values appear on top of lower values.
 */
const OVERLAY_Z_INDEX = {
    // Base layers (defined in HTML template)
    TEXT_CONTENT: 1,           // #text-content
    OVERLAY_CONTAINER: 2,      // #span-overlays container

    // Overlay types (higher = on top)
    ADMIN_KEYWORD: 100,        // Admin-defined keyword highlights (dashed border)
    AI_KEYWORD: 110,           // AI-suggested keyword highlights (solid border)
    USER_SPAN: 120,            // User-created span annotations (filled)

    // Interactive elements (must be above overlays)
    SPAN_CONTROLS: 200,        // Label + delete button
    TOOLTIP: 300               // Hover tooltips
};

/**
 * Get font metrics for positioning calculations
 */
function getFontMetrics(container) {
    const computedStyle = window.getComputedStyle(container);
    const fontSize = parseFloat(computedStyle.fontSize);
    const fontFamily = computedStyle.fontFamily;
    const lineHeight = parseFloat(computedStyle.lineHeight) || fontSize * 1.2;

    const canvas = document.createElement('canvas');
    const ctx = canvas.getContext('2d');
    ctx.font = `${fontSize}px ${fontFamily}`;

    const testChars = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ';
    const charWidths = {};

    for (let char of testChars) {
        charWidths[char] = ctx.measureText(char).width;
    }

    const totalWidth = Object.values(charWidths).reduce((sum, width) => sum + width, 0);
    const averageCharWidth = totalWidth / Object.keys(charWidths).length;

    return {
        fontSize,
        fontFamily,
        lineHeight,
        averageCharWidth,
        charWidths,
        containerPadding: {
            top: parseFloat(computedStyle.paddingTop) || 0,
            left: parseFloat(computedStyle.paddingLeft) || 0,
            right: parseFloat(computedStyle.paddingRight) || 0,
            bottom: parseFloat(computedStyle.paddingBottom) || 0
        }
    };
}

/**
 * Unified Positioning Strategy for Text Span Annotation
 */
class UnifiedPositioningStrategy {
    constructor(container) {
        this.container = container;
        this.fontMetrics = null;
        this.canonicalText = null;
        this.isInitialized = false;
    }

    async initialize() {
        await this.waitForElements();
        await this.waitForFontMetrics();
        this.canonicalText = this.getCanonicalText();
        this.fontMetrics = this.getFontMetrics();
        this.isInitialized = true;
    }

    async waitForElements() {
        return new Promise((resolve) => {
            const check = () => {
                if (this.container && this.container.textContent && this.container.textContent.trim()) {
                    resolve();
                } else {
                    setTimeout(check, 50);
                }
            };
            check();
        });
    }

    async waitForFontMetrics() {
        return new Promise((resolve) => {
            if (document.fonts && document.fonts.ready) {
                document.fonts.ready.then(() => {
                    setTimeout(resolve, 200);
                });
            } else {
                setTimeout(resolve, 800);
            }
        });
    }

    // Non-transcript descendants whose text must NOT count toward span offsets.
    // Kept in sync with the three collectTextNodes walks so the offset space,
    // getCanonicalText(), and the bounds check all agree on one basis.
    static shouldSkipForOffsets(node) {
        return node.id === 'span-overlays' ||
            node.classList.contains('span-overlays-field') ||
            node.classList.contains('span-link-simple-arcs') ||
            node.classList.contains('span-link-arcs-layer') ||
            node.classList.contains('turn-anno-slot') ||
            // The legacy dialogue `per_turn_ratings` widget writes real text
            // (a schema label and every scale value) inside the span container.
            // It was never skipped, so any dialogue combining spans with
            // per_turn_ratings measured offsets against text the server's
            // reconstruct_dialogue_dom_text() does not produce.
            node.classList.contains('per-turn-rating') ||
            node.classList.contains('per-turn-rating-group') ||
            node.hasAttribute('data-span-offset-skip') ||
            node.nodeName === 'svg' ||
            node.namespaceURI === 'http://www.w3.org/2000/svg';
    }

    getCanonicalText() {
        // The server writes the exact rendered text and marks it: use it as
        // is. Stripping or collapsing it again made it shorter than the
        // offsets the walk below counts whenever the text held an entity, a
        // literal "<", or a space next to a line break.
        if (this.container.getAttribute('data-offset-basis') === 'dom' &&
                this.container.hasAttribute('data-original-text')) {
            return this.container.getAttribute('data-original-text');
        }
        if (this.container.hasAttribute('data-original-text')) {
            const originalText = this.container.getAttribute('data-original-text');
            const cleanText = originalText.replace(/<[^>]*>/g, '').trim();
            return this.normalizeText(cleanText);
        }
        // No data-original-text (dialogue / audio_dialogue / MAD span targets):
        // fall back to DOM text, collected with the SAME skip rules the offset
        // walk uses so canonical text and offsets share one basis.
        //
        // Deliberately NOT normalized: getOffsetsFromSelection() sums raw
        // node.textContent.length, so the offset space includes the whitespace
        // between bubble elements. Collapsing it here would make this text
        // shorter than the offsets it is indexed by — slicing it would return
        // text shifted by the whitespace preceding the span, and the bounds
        // check in createSpanWithAlgorithm() would reject spans near the end.
        let textContent = '';
        const collect = (node) => {
            if (node.nodeType === Node.TEXT_NODE) {
                textContent += node.textContent;
            } else if (node.nodeType === Node.ELEMENT_NODE) {
                if (UnifiedPositioningStrategy.shouldSkipForOffsets(node)) return;
                for (const child of node.childNodes) collect(child);
            }
        };
        collect(this.container);
        return textContent;
    }

    /**
     * How much of the container's whitespace the browser actually keeps.
     *
     * Asked of the computed style rather than a list of class names. The
     * class allowlist this replaced named the code displays and nothing else,
     * so a `document` field -- which carries `white-space: pre-wrap` via
     * `.document-preserve-structure` -- had its newlines collapsed out of the
     * offset basis while the offset walk went on counting them. The basis
     * ended up one character short per collapsed run, which put the tail of
     * every such field past the bounds check in createSpanWithAlgorithm() and
     * made it silently unselectable.
     *
     * @returns {'all'|'newlines'|'none'} how much whitespace to preserve.
     */
    preservedWhitespace() {
        if (!this.container) return 'none';
        let whiteSpace = '';
        try {
            whiteSpace = window.getComputedStyle(this.container).whiteSpace || '';
        } catch (e) {
            whiteSpace = '';
        }
        if (/^(pre|pre-wrap|break-spaces)$/.test(whiteSpace)) return 'all';
        if (whiteSpace === 'pre-line') return 'newlines';
        // Code displays keep their newlines even if the computed style did not
        // say so -- an unstyled <pre> inside one still lays out as preformatted.
        if (this.container.closest('.code-display') ||
            this.container.closest('.code-simple') ||
            this.container.querySelector('pre')) {
            return 'newlines';
        }
        return 'none';
    }

    normalizeText(text) {
        const preserved = this.preservedWhitespace();
        // Nothing to normalise, and nothing to trim: the offset walk sums raw
        // node.textContent.length, so any character removed here shifts every
        // offset that follows it.
        if (preserved === 'all') return text;
        if (preserved === 'newlines') {
            // Only normalize multiple spaces to single space, keep newlines
            return text.replace(/[ \t]+/g, ' ').trim();
        }
        // For regular text, normalize all whitespace
        return text.replace(/\s+/g, ' ').trim();
    }

    getFontMetrics() {
        return getFontMetrics(this.container);
    }

    createSpanFromSelection(selection, options = {}) {
        if (!this.isInitialized) {
            return null;
        }

        // span_units: a selection (or a click) grows to the units it touches.
        const snapUnits = options.snapUnits;
        let selectedText = selection.toString().trim();
        if (!selectedText && !snapUnits) {
            return null;
        }

        // Calculate offset directly from the selection range by walking the DOM
        // This avoids text normalization mismatches between indexOf and DOM text
        let offsets = this.getOffsetsFromSelection(selection);
        if (!offsets) {
            console.warn('[SpanCore] Could not calculate offsets from selection');
            return null;
        }
        if (snapUnits) {
            const snapped = spanSnapToUnits(snapUnits, offsets.start, offsets.end);
            if (!snapped) return null;
            offsets = snapped;
            const basis = this.getCanonicalText();
            selectedText = basis.slice(spanCodePointToUtf16(basis, offsets.start),
                                       spanCodePointToUtf16(basis, offsets.end));
        }

        console.log('[SpanCore] createSpanFromSelection: container=' + (this.container ? this.container.id : 'NULL') + ' start=' + offsets.start + ' end=' + offsets.end + ' selected="' + selectedText + '"');

        return this.createSpanWithAlgorithm(offsets.start, offsets.end, selectedText, options);
    }

    /**
     * Calculate character offsets from a selection by walking the DOM tree.
     * This gives us the exact position in the raw DOM text, avoiding normalization issues.
     */
    getOffsetsFromSelection(selection) {
        if (!selection.rangeCount) return null;

        const range = selection.getRangeAt(0);
        const startContainer = range.startContainer;
        const endContainer = range.endContainer;
        const startOffset = range.startOffset;
        const endOffset = range.endOffset;

        // Walk through text nodes to find cumulative offset
        const textNodes = [];
        let cumulativeOffset = 0;

        const collectTextNodes = (node) => {
            if (node.nodeType === Node.TEXT_NODE) {
                textNodes.push({
                    node: node,
                    start: cumulativeOffset,
                    end: cumulativeOffset + node.textContent.length
                });
                cumulativeOffset += node.textContent.length;
            } else if (node.nodeType === Node.ELEMENT_NODE) {
                // Skip non-transcript overlays whose own text must NOT count toward
                // character offsets (span overlay containers, the span-link arc SVG
                // with its numbered <text> badges, and the per-turn rating slots that
                // turn-annotations.js writes dynamic text into). Shared predicate so
                // every walk + getCanonicalText() agree on one offset basis.
                if (UnifiedPositioningStrategy.shouldSkipForOffsets(node)) {
                    return;
                }
                for (const child of node.childNodes) {
                    collectTextNodes(child);
                }
            }
        };
        collectTextNodes(this.container);

        const absoluteStart = this.resolveBoundaryOffset(
            textNodes, startContainer, startOffset);
        const absoluteEnd = this.resolveBoundaryOffset(
            textNodes, endContainer, endOffset);

        if (absoluteStart === null || absoluteEnd === null) {
            console.warn('[SpanCore] Could not find absolute offsets for selection ' +
                '(the selection did not start or end inside the annotatable text)', {
                startContainer: startContainer.nodeName,
                endContainer: endContainer.nodeName,
                startOffset,
                endOffset
            });
            return null;
        }

        // The walk above counts UTF-16 code units, because that is what a DOM
        // Range offset and node.textContent.length are. Hand back code points:
        // everything past this return -- the overlay dataset, the save payload,
        // user_state.json -- is read by Python.
        const basis = this.getCanonicalText();
        return {
            start: spanUtf16ToCodePoint(basis, absoluteStart),
            end: spanUtf16ToCodePoint(basis, absoluteEnd)
        };
    }

    /**
     * The character offset of a DOM boundary point, in the walk's own space.
     *
     * A boundary is a (container, offset) pair. When the container is a text
     * node the answer is arithmetic. When it is an ELEMENT the boundary sits
     * *between* that element's children, and the answer is "how much collected
     * text precedes it".
     *
     * That element case used to be two special-cased branches: one that only
     * ran when `startOffset < childNodes.length`, and one that only ran when
     * `endOffset > 0`. A drag that begins at the end of an existing span, or
     * ends at the beginning of one, produces exactly the two boundaries those
     * branches excluded -- so the selection resolved to null and the span was
     * refused. Partially overlapping an existing span is the normal way to
     * mark a longer phrase over a shorter one, and it was the one gesture that
     * could not be made. (Enclosing a span worked, which is why it first
     * looked like a same-scheme problem.)
     *
     * Measured with a collapsed Range rather than by inspecting child indices,
     * so every boundary shape a browser can produce resolves the same way.
     *
     * @returns {number|null} the offset, or null when the boundary is outside
     *   the annotatable text entirely.
     */
    resolveBoundaryOffset(textNodes, container, offset) {
        if (!container) return null;

        for (const tn of textNodes) {
            if (tn.node === container) return tn.start + offset;
        }
        if (container.nodeType !== Node.ELEMENT_NODE) return null;

        const probe = document.createRange();
        try {
            probe.setStart(container, offset);
            probe.collapse(true);
        } catch (e) {
            return null;
        }

        // Everything that ends at or before the boundary precedes it. Nothing
        // ending before it means the boundary sits ahead of all collected
        // text, which is offset 0 -- not a failure.
        let resolved = 0;
        let inRange = false;
        for (const tn of textNodes) {
            let position;
            try {
                position = probe.comparePoint(tn.node, tn.node.length);
            } catch (e) {
                continue;   // a node outside the probe's root
            }
            if (position <= 0) {
                resolved = tn.end;
                inRange = true;
            } else {
                inRange = true;
                break;
            }
        }
        return inRange ? resolved : null;
    }

    createSpanWithAlgorithm(start, end, text, options = {}) {
        if (!this.isInitialized) {
            return null;
        }

        const canonicalText = this.getCanonicalText();
        // Code point length, to match the space `start`/`end` are expressed in.
        const canonicalLength = spanCodePointLength(canonicalText);
        if (start < 0 || end > canonicalLength || start >= end) {
            console.warn('[SpanCore] Refusing a span outside the text it indexes:',
                { start, end, textLength: canonicalLength,
                  container: this.container ? this.container.id : null });
            return null;
        }

        // Use getPositionsFromOffsets (offset-based) instead of getTextPositions (indexOf-based).
        // getTextPositions ignores start/end and uses indexOf(text) on data-original-text,
        // which can return wrong positions when data-original-text differs from DOM text.
        const positions = this.getPositionsFromOffsets(start, end);
        if (!positions || positions.length === 0) {
            return null;
        }

        // Validate positions
        const invalidPositions = positions.filter(p =>
            p.x < -1000 || p.y < -1000 || p.width <= 0 || p.height <= 0 ||
            p.x > 10000 || p.y > 10000 || p.width > 5000 || p.height > 500
        );
        if (invalidPositions.length > 0) {
            console.warn('[SpanCore] Some positions look invalid:', invalidPositions);
        }

        const span = {
            // Use a temporary ID - will be replaced with deterministic ID when label/schema are set
            id: `span_${start}_${end}_${Date.now()}`,
            start: start,
            end: end,
            text: text,
            label: 'unknown',
            color: null
        };

        // Store the positions for later ID generation
        span._tempPositions = { start, end };

        // Pass options (including color) to createOverlay
        const overlay = this.createOverlay(span, positions, options);
        if (!overlay) {
            return null;
        }

        return { span, overlay, positions };
    }

    getTextPositions(start, end, text) {
        // Use this.container (the element passed to the strategy constructor)
        // instead of hardcoded #text-content, so multi-field mode works
        const textElement = this.container || document.getElementById('text-content');
        if (!textElement) {
            return null;
        }

        let actualText = textElement.getAttribute('data-original-text');
        const domTextContent = textElement.textContent || textElement.innerText || '';

        if (!actualText) {
            actualText = domTextContent;
        }

        const targetStart = actualText.indexOf(text);
        if (targetStart === -1) {
            return null;
        }

        const targetEnd = targetStart + text.length;
        const range = document.createRange();

        // Collect all text nodes with their cumulative offsets
        const textNodes = [];
        let cumulativeOffset = 0;

        const collectTextNodes = (node) => {
            if (node.nodeType === Node.TEXT_NODE) {
                textNodes.push({
                    node: node,
                    text: node.textContent,
                    start: cumulativeOffset,
                    end: cumulativeOffset + node.textContent.length
                });
                cumulativeOffset += node.textContent.length;
            } else if (node.nodeType === Node.ELEMENT_NODE) {
                // Skip non-transcript overlays whose own text must NOT count toward
                // character offsets (span overlay containers, the span-link arc SVG
                // with its numbered <text> badges, and the per-turn rating slots that
                // turn-annotations.js writes dynamic text into). Shared predicate so
                // every walk + getCanonicalText() agree on one offset basis.
                if (UnifiedPositioningStrategy.shouldSkipForOffsets(node)) {
                    return;
                }
                for (const child of node.childNodes) {
                    collectTextNodes(child);
                }
            }
        };

        collectTextNodes(textElement);

        if (textNodes.length === 0) {
            return null;
        }

        // Find the text nodes containing start and end positions
        let startNode = null, startOffset = 0;
        let endNode = null, endOffset = 0;

        for (const tn of textNodes) {
            if (startNode === null && targetStart >= tn.start && targetStart < tn.end) {
                startNode = tn.node;
                startOffset = targetStart - tn.start;
            }
            if (targetEnd > tn.start && targetEnd <= tn.end) {
                endNode = tn.node;
                endOffset = targetEnd - tn.start;
            }
        }

        try {
            range.setStart(startNode, startOffset);
            range.setEnd(endNode, endOffset);
        } catch (error) {
            console.error('[SpanCore] Error setting range:', error);
            return null;
        }

        const rects = mergeLineRects(range.getClientRects());
        if (rects.length === 0) {
            return null;
        }

        // Use the text element itself for positioning reference
        // This ensures consistency with overlay positioning which is inside the text element
        const containerRect = textElement.getBoundingClientRect();

        const positions = Array.from(rects).map((rect) => ({
            x: rect.left - containerRect.left,
            y: rect.top - containerRect.top,
            width: rect.width,
            height: rect.height
        }));

        return positions;
    }

    /**
     * Get screen positions for text at specific character offsets.
     * Unlike getTextPositions(), this uses the provided offsets directly
     * instead of searching for the text with indexOf().
     *
     * @param {number} start - Start character offset in the text
     * @param {number} end - End character offset in the text
     * @returns {Array<{x, y, width, height}>|null} Screen positions relative to container, or null on error
     */
    getPositionsFromOffsets(start, end) {
        // Use this.container instead of hardcoded #text-content
        const textElement = this.container || document.getElementById('text-content');
        if (!textElement) {
            console.warn('[SpanCore] getPositionsFromOffsets: text-content element not found');
            return null;
        }

        // `start`/`end` arrive as code point offsets -- from a stored span, an
        // AI suggestion, or a keyword highlight, all of which were measured in
        // Python. The walk below counts UTF-16 code units, so convert first.
        const offsetBasis = this.getCanonicalText();
        start = spanCodePointToUtf16(offsetBasis, start);
        end = spanCodePointToUtf16(offsetBasis, end);

        // Collect text nodes with cumulative offsets
        const textNodes = [];
        let cumulativeOffset = 0;

        const collectTextNodes = (node) => {
            if (node.nodeType === Node.TEXT_NODE) {
                textNodes.push({
                    node: node,
                    start: cumulativeOffset,
                    end: cumulativeOffset + node.textContent.length
                });
                cumulativeOffset += node.textContent.length;
            } else if (node.nodeType === Node.ELEMENT_NODE) {
                // Skip non-transcript overlays whose own text must NOT count toward
                // character offsets (span overlay containers, the span-link arc SVG
                // with its numbered <text> badges, and the per-turn rating slots that
                // turn-annotations.js writes dynamic text into). Shared predicate so
                // every walk + getCanonicalText() agree on one offset basis.
                if (UnifiedPositioningStrategy.shouldSkipForOffsets(node)) {
                    return;
                }
                for (const child of node.childNodes) {
                    collectTextNodes(child);
                }
            }
        };
        collectTextNodes(textElement);

        if (textNodes.length === 0) {
            console.warn('[SpanCore] getPositionsFromOffsets: no text nodes found');
            return null;
        }

        // Find nodes containing start and end positions
        let startNode = null, startOffset = 0;
        let endNode = null, endOffset = 0;

        for (const tn of textNodes) {
            // Find start node
            if (startNode === null && start >= tn.start && start < tn.end) {
                startNode = tn.node;
                startOffset = start - tn.start;
            }
            // Find end node (can be same as start node)
            if (end > tn.start && end <= tn.end) {
                endNode = tn.node;
                endOffset = end - tn.start;
            }
        }

        if (!startNode || !endNode) {
            console.warn('[SpanCore] getPositionsFromOffsets: could not find text nodes for offsets', { start, end, totalLength: cumulativeOffset });
            return null;
        }

        // Create range and get bounding rectangles
        const range = document.createRange();
        try {
            range.setStart(startNode, startOffset);
            range.setEnd(endNode, endOffset);
        } catch (e) {
            console.error('[SpanCore] getPositionsFromOffsets: error setting range:', e);
            return null;
        }

        const rects = mergeLineRects(range.getClientRects());
        if (rects.length === 0) {
            console.warn('[SpanCore] getPositionsFromOffsets: no client rects returned');
            return null;
        }

        // Convert to positions relative to the text element container itself
        // This ensures consistency with overlay positioning which is also relative to text-content
        const containerRect = textElement.getBoundingClientRect();

        return Array.from(rects).map(rect => ({
            x: rect.left - containerRect.left,
            y: rect.top - containerRect.top,
            width: rect.width,
            height: rect.height
        }));
    }

    createOverlay(span, positions, options = {}) {
        if (!positions || positions.length === 0) return null;

        const { isAiSpan = false, color = 'rgba(255, 255, 0, 0.3)' } = options;

        // Padding values for visual breathing room around text
        const HORIZONTAL_PADDING = 3;  // px on each side
        const VERTICAL_PADDING = 2;    // px on top and bottom

        const overlay = document.createElement('div');
        overlay.className = isAiSpan ? 'span-overlay-ai' : 'span-overlay-pure';
        overlay.dataset.annotationId = span.id;
        overlay.dataset.start = span.start;
        overlay.dataset.end = span.end;
        overlay.dataset.label = span.label;
        if (span.schema) {
            overlay.dataset.schema = span.schema;
        }
        if (span.target_field) {
            overlay.dataset.targetField = span.target_field;
        }
        if (isAiSpan) {
            overlay.dataset.isAiSpan = 'true';
        }
        // Include entity linking data if present
        if (span.kb_id && span.kb_source) {
            overlay.dataset.kbId = span.kb_id;
            overlay.dataset.kbSource = span.kb_source;
            if (span.kb_label) {
                overlay.dataset.kbLabel = span.kb_label;
            }
            overlay.classList.add('has-entity-link');
        }

        overlay.style.position = 'absolute';
        // Anchor at top-left of #span-overlays. Without explicit top/left, the browser
        // uses the "hypothetical static position" which is offset by any rendered whitespace
        // inside #span-overlays (caused by white-space:pre-wrap inherited from #text-content).
        overlay.style.top = '0';
        overlay.style.left = '0';
        overlay.style.pointerEvents = 'none';
        overlay.style.zIndex = isAiSpan ? OVERLAY_Z_INDEX.AI_KEYWORD : OVERLAY_Z_INDEX.USER_SPAN;

        positions.forEach((pos) => {
            const segment = document.createElement('div');
            segment.className = 'span-highlight-segment';
            segment.style.position = 'absolute';
            // Add padding: position starts earlier, dimensions are larger
            segment.style.left = `${pos.x - HORIZONTAL_PADDING}px`;
            segment.style.top = `${pos.y - VERTICAL_PADDING}px`;
            segment.style.width = `${pos.width + 2 * HORIZONTAL_PADDING}px`;
            segment.style.height = `${pos.height + 2 * VERTICAL_PADDING}px`;

            if (isAiSpan) {
                // AI spans use a box/border style instead of background highlight
                segment.style.backgroundColor = 'transparent';
                segment.style.border = `2px solid ${color}`;
                segment.style.borderRadius = '3px';
                segment.style.boxShadow = `0 0 4px ${color}`;
            } else {
                segment.style.backgroundColor = spanFillColour(color);
                segment.style.border = `1px solid ${spanEdgeColour(color)}`;
                segment.style.borderRadius = '4px';
            }
            segment.style.pointerEvents = 'none';
            overlay.appendChild(segment);
        });

        if (!isAiSpan) {
            // Regular spans get labels and delete buttons
            // Position label and delete button together above the segment start
            const segmentLeft = positions[0].x - HORIZONTAL_PADDING;
            const segmentTop = positions[0].y - VERTICAL_PADDING;

            // Create a container for label + delete button so they stay together
            // Position above the highlight - allow negative values to go above container
            const controlsContainer = document.createElement('div');
            controlsContainer.className = 'span-controls';
            controlsContainer.style.position = 'absolute';
            controlsContainer.style.left = `${segmentLeft}px`;
            // The chip is a fixed 18px tall and sits with its bottom 1px
            // above the glyphs it labels, inside the gutter that
            // .span-labels-on opens between lines. It used to sit at -22px
            // and inherit the text's 2.35 line-height, which made it 30px
            // tall: it covered the top of its own word and, on wrapped text,
            // the bottom of the line above.
            const CHIP_HEIGHT = 18;
            controlsContainer.style.top = `${segmentTop + VERTICAL_PADDING - 1 - CHIP_HEIGHT}px`;
            controlsContainer.style.height = `${CHIP_HEIGHT}px`;
            controlsContainer.style.lineHeight = '1';
            controlsContainer.style.display = 'flex';
            controlsContainer.style.alignItems = 'center';
            controlsContainer.style.gap = '4px';
            controlsContainer.style.pointerEvents = 'auto';
            controlsContainer.style.zIndex = '10';

            // Check if span labels should be shown (config: show_span_labels)
            const spanForm = document.querySelector('.annotation-form.span[data-show-span-labels="false"]');
            const showLabels = !spanForm;

            if (showLabels) {
                const label = document.createElement('div');
                label.className = 'span-label';
                // A label's `abbreviation` is the chip text; the full name
                // stays in the tooltip. The picker checkbox carries it, so a
                // span restored from the server gets it as a new one does.
                const picker = document.getElementById(`${span.schema}_${span.label}`);
                const abbreviation = picker && picker.dataset ? picker.dataset.abbreviation : '';
                label.textContent = abbreviation || span.label;
                label.title = span.label;
                // Read by the compact (dot) form, so a collapsed chip still
                // says which code it is by colour.
                label.style.setProperty('--span-colour', color);
                // Override CSS positioning to work in flex container
                label.style.position = 'static';
                label.style.top = 'auto';
                label.style.left = 'auto';
                label.style.backgroundColor = 'rgba(0, 0, 0, 0.85)';
                label.style.color = 'white';
                label.style.padding = '2px 6px';
                label.style.borderRadius = '3px';
                label.style.fontSize = '12px';
                label.style.lineHeight = '14px';
                label.style.fontWeight = '500';
                label.style.whiteSpace = 'nowrap';
                label.style.display = 'block';
                controlsContainer.appendChild(label);
            }

            const deleteBtn = document.createElement('button');
            deleteBtn.className = 'span-delete-btn';
            deleteBtn.textContent = '×';
            deleteBtn.type = 'button';
            deleteBtn.setAttribute('aria-label', `Remove ${span.label} span`);
            deleteBtn.title = `Remove ${span.label} span`;
            // Colour comes from span-styles.css (--destructive).
            deleteBtn.style.color = 'white';
            deleteBtn.style.border = 'none';
            deleteBtn.style.borderRadius = '50%';
            deleteBtn.style.width = '16px';
            deleteBtn.style.height = '16px';
            deleteBtn.style.minWidth = '16px';
            deleteBtn.style.minHeight = '16px';
            deleteBtn.style.padding = '0';
            deleteBtn.style.margin = '0';
            deleteBtn.style.fontSize = '12px';
            deleteBtn.style.fontFamily = 'Arial, sans-serif';
            deleteBtn.style.fontWeight = 'bold';
            deleteBtn.style.lineHeight = '1';
            deleteBtn.style.textAlign = 'center';
            deleteBtn.style.cursor = 'pointer';
            deleteBtn.style.display = 'flex';
            deleteBtn.style.alignItems = 'center';
            deleteBtn.style.justifyContent = 'center';
            deleteBtn.style.flexShrink = '0';
            // Reset any CSS positioning that might interfere. Relative rather
            // than static so span-styles.css can give the 16px glyph a 24px
            // hit area with ::after.
            deleteBtn.style.position = 'relative';
            deleteBtn.style.top = 'auto';
            deleteBtn.style.right = 'auto';
            deleteBtn.style.left = 'auto';
            deleteBtn.onclick = (e) => {
                e.stopPropagation();
                // Immediately remove this overlay from DOM for instant visual feedback
                const overlayElement = e.target.closest('.span-overlay-pure');
                if (overlayElement) {
                    overlayElement.remove();
                }
                // Then process the server-side delete
                if (window.spanManager) {
                    window.spanManager.deleteSpan(span.id);
                }
            };
            controlsContainer.appendChild(deleteBtn);

            // Per-span attributes (a claim's stance): the value chip that
            // opens the attribute panel. span-attributes.js, loaded only
            // when a span scheme declares `attributes`.
            if (window.SpanAttributes && span.schema) {
                window.SpanAttributes.decorate(overlay, span, controlsContainer);
            }

            overlay.appendChild(controlsContainer);
        }

        return overlay;
    }

    validateSpan(span) {
        if (!this.isInitialized) return false;
        const { start, end, text } = span;
        if (start >= end || start < 0 || end > this.canonicalText.length) return false;
        const coveredText = this.canonicalText.substring(start, end);
        return coveredText === text;
    }
}

/**
 * A stable colour for a label the server never assigned one to.
 *
 * Module-level and exposed on `window` because two very different surfaces
 * need it: span overlays here, and the drawing palettes that codebook.js
 * extends with runtime codes. A code minted during open coding has to look the
 * same wherever it appears, and two hash functions would guarantee it did not.
 *
 * @param {string} label
 * @returns {string} an "(r, g, b)" triple, the shape /api/colors uses
 */
function paletteColorFor(label) {
    const key = String(label == null ? '' : label);
    let hash = 0;
    for (let i = 0; i < key.length; i++) {
        hash = ((hash << 5) - hash + key.charCodeAt(i)) | 0;
    }
    const palette = SpanManager.FALLBACK_PALETTE;
    return palette[Math.abs(hash) % palette.length];
}

if (typeof window !== 'undefined') {
    window.potatoPaletteColor = paletteColorFor;
}

/*
 * A span highlight is painted ON TOP of the text it covers, so its alpha
 * decides how readable the labelled words are. /api/colors sends label
 * colours at alpha 0.8 (the same values label chips and image tools use),
 * and painting that straight onto the text left it at 1.7:1 in the worst
 * palette colour -- the words being labelled were the hardest text on the
 * page to read. At 0.2 the worst palette colour keeps the covered text at
 * 11.6:1, and two overlapping spans of the same colour at 6.9:1. The border
 * stays at 0.8 so the extent of the span is still obvious.
 */
const SPAN_FILL_ALPHA = 0.2;
const SPAN_EDGE_ALPHA = 0.8;

/**
 * Parse "rgba(r, g, b, a)", "rgb(r, g, b)", the "(r, g, b)" triple
 * /api/colors uses, or "#rgb"/"#rrggbb".
 * @returns {number[]|null} [r, g, b, a], or null for anything else
 */
function spanColourParts(colour) {
    const s = String(colour == null ? '' : colour).trim();
    const hex = s.match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i);
    if (hex) {
        let h = hex[1];
        if (h.length === 3) h = h.split('').map((c) => c + c).join('');
        return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16), 1];
    }
    const m = s.match(/^(?:rgba?)?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+)\s*)?\)$/i);
    if (!m) return null;
    return [Number(m[1]), Number(m[2]), Number(m[3]), m[4] === undefined ? 1 : Number(m[4])];
}

/** The fill for a highlight segment: the label's hue at no more than SPAN_FILL_ALPHA. */
function spanFillColour(colour) {
    const p = spanColourParts(colour);
    if (!p) return `color-mix(in srgb, ${colour} ${SPAN_FILL_ALPHA * 100}%, transparent)`;
    return `rgba(${p[0]}, ${p[1]}, ${p[2]}, ${Math.min(p[3], SPAN_FILL_ALPHA)})`;
}

/** The outline for a highlight segment: the label's hue at SPAN_EDGE_ALPHA. */
function spanEdgeColour(colour) {
    const p = spanColourParts(colour);
    if (!p) return colour;
    return `rgba(${p[0]}, ${p[1]}, ${p[2]}, ${SPAN_EDGE_ALPHA})`;
}

if (typeof window !== 'undefined') {
    window.potatoSpanFillColour = spanFillColour;
}

/**
 * Frontend Span Manager for Potato Annotation Platform
 */
class SpanManager {
    /**
     * Mirrors SPAN_COLOR_PALETTE in potato/server_utils/schemas/span.py, so a
     * label coloured here is indistinguishable from one the server coloured.
     * Kept in step by tests/unit/test_span_palette_parity.py.
     */
    static FALLBACK_PALETTE = [
        '(110, 86, 207)', '(239, 68, 68)', '(113, 113, 122)', '(245, 158, 11)',
        '(16, 185, 129)', '(59, 130, 246)', '(220, 38, 38)', '(139, 92, 246)',
        '(156, 163, 175)', '(107, 114, 128)', '(55, 65, 81)', '(249, 115, 22)',
        '(6, 182, 212)', '(236, 72, 153)', '(5, 150, 105)', '(124, 58, 237)',
        '(22, 163, 74)', '(234, 88, 12)', '(37, 99, 235)', '(127, 29, 29)',
        '(168, 85, 247)', '(34, 197, 94)',
    ];

    constructor() {
        this.annotations = { spans: [] };
        this.colors = {};
        this.selectedLabel = null;
        this.selectedTargetField = '';
        this.currentSchema = null;
        this.isInitialized = false;
        this.currentInstanceId = null;
        this.lastKnownInstanceId = null;
        this.positioningStrategy = null;
        this.schemas = {};

        // Multi-span support: per-field positioning strategies
        this.fieldStrategies = {}; // { fieldKey: UnifiedPositioningStrategy }

        // AI span state tracking
        this.aiSpans = new Map(); // Map<annotationId, Array<overlayElement>>

        // Admin keyword highlight state tracking
        this.keywordHighlights = []; // Array of keyword highlight overlay elements

        // Discontinuous span support: track active span being extended
        this.discontinuousMode = false;
        this.activeDiscontinuousSpan = null; // Span being extended with additional parts

        // Leaving the page aborts in-flight fetches with "Failed to fetch".
        // Keyword highlights load in the background, so a quick Next often
        // lands on one; that is not an error worth logging.
        this.pageUnloading = false;
        if (typeof window !== 'undefined' && window.addEventListener) {
            const markUnloading = () => { this.pageUnloading = true; };
            window.addEventListener('beforeunload', markUnloading);
            window.addEventListener('pagehide', markUnloading);
        }
    }

    // ==================== SCHEMA STATE MANAGEMENT ====================

    /**
     * Set the current schema with validation and logging.
     * This is the ONLY place currentSchema should be modified.
     *
     * @param {string} schema - The schema name to set
     * @param {string} source - Where this call originated (for debugging)
     * @returns {boolean} - Whether the schema was set successfully
     */
    setCurrentSchema(schema, source = 'unknown') {
        if (!schema) {
            console.warn(`[SpanManager] setCurrentSchema called with empty schema from ${source}`);
            return false;
        }

        // Validate schema exists if we have schemas loaded
        if (Object.keys(this.schemas).length > 0 && !this.schemas[schema]) {
            console.warn(`[SpanManager] Schema '${schema}' not found in loaded schemas. Source: ${source}. Available: ${Object.keys(this.schemas).join(', ')}`);
            // Still set it - might be valid but not yet loaded
        }

        const oldSchema = this.currentSchema;
        this.currentSchema = schema;

        if (oldSchema !== schema) {
            console.debug(`[SpanManager] Schema changed: '${oldSchema}' -> '${schema}' (source: ${source})`);
        }

        return true;
    }

    // ==================== AI SPAN METHODS ====================

    /**
     * Insert AI-suggested span highlights for keywords
     * @param {Array} keywords - Array of keyword objects with {label, start, end, text, reasoning}
     * @param {string} annotationId - The annotation ID these AI spans belong to
     */
    /**
     * Insert AI keyword highlights with bordered (unfilled) overlays
     * @param {Array} highlights - Array of {label, start, end, text, schema}
     * @param {string} annotationId - The annotation ID
     */
    insertAiKeywordHighlights(highlights, annotationId) {
        console.log('[SpanManager] insertAiKeywordHighlights called:', { highlights, annotationId });

        if (!highlights || !Array.isArray(highlights) || highlights.length === 0) {
            console.log('[SpanManager] No highlights to insert');
            return;
        }

        this.deleteOneAiSpan(annotationId);

        const spanOverlays = document.getElementById('span-overlays');
        if (!spanOverlays) {
            console.log('[SpanManager] span-overlays element not found');
            return;
        }

        const createdOverlays = [];

        highlights.forEach((highlight) => {
            const { label, start, end, text, schema } = highlight;

            if (!this.positioningStrategy || !this.positioningStrategy.isInitialized) {
                console.warn('[SpanManager] Positioning strategy not initialized');
                return;
            }

            // Use getPositionsFromOffsets() which respects the provided offsets
            // instead of getTextPositions() which does indexOf() and ignores offsets
            const positions = this.positioningStrategy.getPositionsFromOffsets(start, end);
            if (!positions || positions.length === 0) {
                console.warn('[SpanManager] No positions found for highlight:', { start, end, text });
                return;
            }

            // Get color for this label from schema colors
            const color = this.getAiKeywordColor(label, schema);

            const span = {
                id: `ai_keyword_${annotationId}_${start}_${end}_${Date.now()}`,
                start: start,
                end: end,
                text: text,
                label: label
            };

            // Create bordered overlay (not filled)
            const overlay = this.createBorderedOverlay(span, positions, color);

            if (overlay) {
                overlay.dataset.aiAnnotationId = annotationId;
                overlay.title = `${label}: "${text}"`;
                spanOverlays.appendChild(overlay);
                createdOverlays.push(overlay);
            }
        });

        if (createdOverlays.length > 0) {
            this.aiSpans.set(annotationId, createdOverlays);
        }
    }

    /**
     * Create a bordered (unfilled) overlay for keyword highlighting.
     * Used for AI keyword highlights and admin keyword highlights.
     */
    createBorderedOverlay(span, positions, color) {
        // Padding for visual breathing room
        const HORIZONTAL_PADDING = 2;
        const VERTICAL_PADDING = 1;

        const overlay = document.createElement('div');
        overlay.className = 'span-overlay ai-keyword-overlay';
        overlay.dataset.spanId = span.id;
        overlay.dataset.label = span.label;
        overlay.style.position = 'absolute';
        overlay.style.top = '0';
        overlay.style.left = '0';
        overlay.style.pointerEvents = 'none';
        overlay.style.zIndex = OVERLAY_Z_INDEX.AI_KEYWORD;

        positions.forEach((pos) => {
            const segment = document.createElement('div');
            segment.className = 'span-segment ai-keyword-segment';
            segment.style.position = 'absolute';
            // FIX: Use correct property names (x, y not left, top)
            segment.style.left = `${pos.x - HORIZONTAL_PADDING}px`;
            segment.style.top = `${pos.y - VERTICAL_PADDING}px`;
            segment.style.width = `${pos.width + 2 * HORIZONTAL_PADDING}px`;
            segment.style.height = `${pos.height + 2 * VERTICAL_PADDING}px`;
            segment.style.border = `2px solid ${color}`;
            segment.style.borderRadius = '3px';
            segment.style.backgroundColor = 'transparent';
            segment.style.pointerEvents = 'none';
            segment.style.boxSizing = 'border-box';
            overlay.appendChild(segment);
        });

        return overlay;
    }

    /**
     * Get color for AI keyword highlight based on label
     */
    getAiKeywordColor(label, schemaName) {
        // Try to get from loaded colors (with case-insensitive fallback)
        if (this.colors && schemaName && this.colors[schemaName]) {
            const schemaColors = this.colors[schemaName];
            // Try exact match first
            if (schemaColors[label]) {
                const color = schemaColors[label];
                if (color.startsWith('(')) {
                    return `rgba${color.replace(')', ', 0.8)')}`;
                }
                return color;
            }
            // Try case-insensitive match
            const lowerLabel = label.toLowerCase();
            for (const [key, color] of Object.entries(schemaColors)) {
                if (key.toLowerCase() === lowerLabel) {
                    if (color.startsWith('(')) {
                        return `rgba${color.replace(')', ', 0.8)')}`;
                    }
                    return color;
                }
            }
        }

        // Fallback colors for common labels (case-insensitive)
        const fallbackColors = {
            'positive': 'rgba(34, 197, 94, 0.8)',   // green
            'negative': 'rgba(239, 68, 68, 0.8)',   // red
            'neutral': 'rgba(156, 163, 175, 0.8)', // gray
            'yes': 'rgba(34, 197, 94, 0.8)',        // green
            'no': 'rgba(239, 68, 68, 0.8)',         // red
            'maybe': 'rgba(245, 158, 11, 0.8)',     // amber
        };

        const lowerLabel = label.toLowerCase();
        return fallbackColors[lowerLabel] || 'rgba(245, 158, 11, 0.8)';
    }

    insertAiSpans(keywords, annotationId) {
        console.log('[SpanManager] insertAiSpans called:', { keywords, annotationId });

        if (!keywords || !Array.isArray(keywords) || keywords.length === 0) {
            console.log('[SpanManager] No keywords to insert, returning early');
            return;
        }

        this.deleteOneAiSpan(annotationId);

        const spanOverlays = document.getElementById('span-overlays');
        if (!spanOverlays) {
            console.log('[SpanManager] span-overlays element not found - keyword highlighting only works with span annotation type');
            return;
        }

        const createdOverlays = [];

        keywords.forEach((keyword) => {
            const { label, start, end, text, reasoning } = keyword;

            if (!this.positioningStrategy || !this.positioningStrategy.isInitialized) {
                return;
            }

            const positions = this.positioningStrategy.getTextPositions(start, end, text);
            if (!positions || positions.length === 0) {
                return;
            }

            const span = {
                id: `ai_span_${annotationId}_${start}_${end}_${Date.now()}`,
                start: start,
                end: end,
                text: text,
                label: label || 'keyword'
            };

            const aiColor = 'rgba(245, 158, 11, 0.8)';
            const overlay = this.positioningStrategy.createOverlay(span, positions, {
                isAiSpan: true,
                color: aiColor
            });

            if (overlay) {
                overlay.dataset.aiAnnotationId = annotationId;
                overlay.title = reasoning || `AI suggested: "${text}"`;
                spanOverlays.appendChild(overlay);
                createdOverlays.push(overlay);
            }
        });

        if (createdOverlays.length > 0) {
            this.aiSpans.set(annotationId, createdOverlays);
        }
    }

    /**
     * Clear all AI span highlights
     */
    clearAiSpans() {
        // Everything an AI request drew, from either producer and in whichever
        // container it went to: a multi-field page draws into
        // span-overlays-<field>, which a lookup in #span-overlays never saw.
        // Admin keyword highlights share the span-overlay-ai class for their
        // bordered look, but they belong to the item, not to an AI request:
        // the AI assistant calls this on every click outside the text, and
        // taking them along wiped every keyword the moment an annotator chose
        // an answer. clearKeywordHighlights() owns them.
        this.aiSpans.forEach(overlays => overlays.forEach(o => o && o.remove()));
        document.querySelectorAll(
            '.span-overlay-ai:not(.keyword-highlight-overlay), .ai-keyword-overlay')
            .forEach(overlay => overlay.remove());
        this.aiSpans.clear();
    }

    /**
     * Check if AI spans exist for a specific annotation
     */
    inAiSpans(annotationId) {
        return this.aiSpans.has(annotationId) && this.aiSpans.get(annotationId).length > 0;
    }

    /**
     * Delete AI spans for a specific annotation
     */
    deleteOneAiSpan(annotationId) {
        const overlays = this.aiSpans.get(annotationId);
        if (overlays && overlays.length > 0) {
            overlays.forEach(overlay => {
                if (overlay && overlay.parentNode) {
                    overlay.remove();
                }
            });
        }
        this.aiSpans.delete(annotationId);
    }

    // ==================== CORE SPAN MANAGER METHODS ====================

    async fetchCurrentInstanceIdFromServer() {
        // Phase pages have no instance; asking anyway costs a 404 that the
        // browser logs as a failed load on every consent/instructions page.
        if (window.config && window.config.is_annotation_page === false) {
            this.currentInstanceId = null;
            return null;
        }
        try {
            const response = await fetch('/api/current_instance');
            if (response.status === 404) {
                // Not a failure. Consent, instructions, training and the survey
                // pages have no instance, and the endpoint's own phase guard
                // says so with a 404. Reporting that as an error put two red
                // lines in the console on every phase page and buried the
                // errors that mean something.
                this.currentInstanceId = null;
                return null;
            }
            if (!response.ok) {
                throw new Error(`Failed to fetch current instance: ${response.status}`);
            }
            const data = await response.json();
            const serverInstanceId = data.instance_id;

            if (this.currentInstanceId !== serverInstanceId && this.currentInstanceId !== null) {
                this.clearAllStateAndOverlays();
            }

            this.currentInstanceId = serverInstanceId;
            this.lastKnownInstanceId = serverInstanceId;

            return serverInstanceId;
        } catch (error) {
            console.error('[SpanManager] Error fetching current instance ID:', error);
            return null;
        }
    }

    /**
     * The instance this annotation page was rendered for, or null.
     *
     * Read from the server-rendered `#instance_id` rather than asked of
     * /api/current_instance: that request sat on the path to hiding the
     * loading state, one round trip before the spans could even be requested.
     * The DOM is also the better answer -- it names the text on screen, where
     * the server's current instance may already be another one if a second tab
     * moved the annotator on. Null off the annotation page (phase pages,
     * adjudication), which keeps asking the server as before.
     */
    renderedInstanceId() {
        if (!window.config || !window.config.is_annotation_page) return null;
        const el = document.getElementById('instance_id');
        return (el && el.value) ? el.value : null;
    }

    /** Make `instanceId` current, as fetchCurrentInstanceIdFromServer() does. */
    adoptInstanceId(instanceId) {
        if (this.currentInstanceId !== instanceId && this.currentInstanceId !== null) {
            this.clearAllStateAndOverlays();
        }
        this.currentInstanceId = instanceId;
        this.lastKnownInstanceId = instanceId;
        return instanceId;
    }

    /**
     * Initialize once, however many callers ask.
     *
     * The 1 s retry at the bottom of this file fires whenever initialization
     * has not *finished*, and over any real network it has not: it waits on
     * fonts and four requests. The retry then started a second run alongside
     * the first, which bound every text-selection listener twice.
     */
    initialize() {
        if (!this._initializing) {
            this._initializing = this.initializeNow().finally(() => {
                this._initializing = null;
            });
        }
        return this._initializing;
    }

    async initializeNow() {
        try {
            const renderedId = this.renderedInstanceId();
            const serverInstanceId = renderedId
                ? this.adoptInstanceId(renderedId)
                : await this.fetchCurrentInstanceIdFromServer();
            if (!serverInstanceId) {
                // A page with no instance is a page with nothing to span.
                spanCoreDebugLog('[SpanManager] No current instance; not initialising');
                return false;
            }

            // Set up event listeners early (before async strategy init that might block)
            this.setupEventListeners();

            // Before any strategy measures the text: opening the label gutter
            // changes line-height, and positions taken beforehand would be
            // stale the moment it applied.
            this.applyLabelGutter();

            // Check for instance_display span target fields first
            const spanTargetFields = document.querySelectorAll('.display-field[data-span-target="true"]');
            console.log('[SpanManager] init: found', spanTargetFields.length, 'span target fields');
            if (spanTargetFields.length > 0) {
                // Multi-span / instance_display mode
                for (const field of spanTargetFields) {
                    const fieldKey = field.dataset.fieldKey;
                    const textContent = field.querySelector('.text-content');
                    console.log('[SpanManager] init: field', fieldKey, 'textContent=', textContent?.id);
                    if (textContent && fieldKey) {
                        // Ensure text content has position: relative for overlay positioning
                        // This is critical: overlays are positioned relative to textContent itself
                        if (!textContent.style.position || textContent.style.position === 'static') {
                            textContent.style.position = 'relative';
                        }

                        // Create span-overlays container for this field if not present
                        // Append INSIDE textContent so positions are relative to the same container
                        let overlaysEl = textContent.querySelector('.span-overlays-field');
                        if (!overlaysEl) {
                            overlaysEl = document.createElement('div');
                            overlaysEl.className = 'span-overlays-field';
                            overlaysEl.id = `span-overlays-${fieldKey}`;
                            overlaysEl.style.cssText = 'position: absolute; top: 0; left: 0; right: 0; bottom: 0; pointer-events: none; z-index: 2;';
                            textContent.appendChild(overlaysEl);
                        }

                        const strategy = new UnifiedPositioningStrategy(textContent);
                        await strategy.initialize();
                        this.fieldStrategies[fieldKey] = strategy;
                        console.log('[SpanManager] init: strategy ready for', fieldKey);
                    }
                }
                // Use the first field as the default positioning strategy
                const firstKey = Object.keys(this.fieldStrategies)[0];
                if (firstKey) {
                    this.positioningStrategy = this.fieldStrategies[firstKey];
                }
            } else {
                // Legacy single-field mode
                const textContent = document.getElementById('text-content');
                if (textContent) {
                    this.positioningStrategy = new UnifiedPositioningStrategy(textContent);
                    await this.positioningStrategy.initialize();
                }
            }

            await this.loadSchemas();
            await this.loadColors();
            this.setupResizeHandler();
            this.setupOverlayInteractions();
            await this.loadAnnotations(serverInstanceId);

            // Auto-select the label if a span schema has exactly one label
            this.autoSelectSingleLabel();

            this.isInitialized = true;
            return true;
        } catch (error) {
            console.error('[SpanManager] Initialization failed:', error);
            this.isInitialized = false;
            return false;
        }
    }

    async loadColors() {
        try {
            const response = await fetch('/api/colors');
            if (!response.ok) {
                throw new Error(`HTTP ${response.status}: ${response.statusText}`);
            }
            this.colors = await response.json();
        } catch (error) {
            console.warn('[SpanManager] Error loading colors, using defaults:', error.message);
            // Fallback colors - visible purple for better visibility
            const defaultColors = {
                'positive': 'rgba(110, 86, 207, 0.15)',  // Purple
                'negative': 'rgba(239, 68, 68, 0.15)',   // Red
                'neutral': 'rgba(113, 113, 122, 0.15)',  // Gray
                'span': 'rgba(110, 86, 207, 0.15)'       // Purple
            };
            // Structure as { schemaName: { labelName: color } } to match server format
            this.colors = {
                'sentiment': defaultColors,
                'emotion': defaultColors,
                'entity': defaultColors,
                'topic': defaultColors,
                'span': defaultColors
            };
        }
    }

    async loadSchemas() {
        try {
            const response = await fetch('/api/schemas');
            if (!response.ok) {
                throw new Error(`HTTP ${response.status}: ${response.statusText}`);
            }
            this.schemas = await response.json();

            if (!this.currentSchema && Object.keys(this.schemas).length > 0) {
                this.setCurrentSchema(Object.keys(this.schemas)[0], 'loadSchemas');
            }

            return this.schemas;
        } catch (error) {
            console.warn('[SpanManager] Error loading schemas:', error.message);
            return this.extractSchemaFromForms();
        }
    }

    extractSchemaFromForms() {
        const spanForms = document.querySelectorAll('.annotation-form.span');
        if (spanForms.length > 0) {
            const firstSpanForm = spanForms[0];
            const fieldset = firstSpanForm.querySelector('fieldset');
            if (fieldset && fieldset.getAttribute('schema')) {
                return fieldset.getAttribute('schema');
            }
        }
        return null;
    }

    setupEventListeners() {
        const textContainer = document.getElementById('instance-text');
        const textContent = document.getElementById('text-content');

        if (textContainer) {
            textContainer.addEventListener('mouseup', (e) => this.handleTextSelection(e));
            textContainer.addEventListener('keyup', (e) => this.handleTextSelection(e));
        }
        if (textContent) {
            textContent.addEventListener('mouseup', (e) => this.handleTextSelection(e));
            textContent.addEventListener('keyup', (e) => this.handleTextSelection(e));
        }

        // Also listen on instance_display span target fields
        const spanTargetFields = document.querySelectorAll('.display-field[data-span-target="true"]');
        for (const field of spanTargetFields) {
            field.addEventListener('mouseup', (e) => this.handleTextSelection(e));
            field.addEventListener('keyup', (e) => this.handleTextSelection(e));
        }

        // Listen for clicks outside spans to clear discontinuous mode
        document.addEventListener('click', (e) => {
            // If clicking outside span annotation areas, clear discontinuous span
            if (!e.target.closest('.annotation-form.span') &&
                !e.target.closest('#instance-text') &&
                !e.target.closest('.display-field[data-span-target="true"]')) {
                this.clearActiveDiscontinuousSpan();
            }
        });

        document.addEventListener('click', (e) => {
            if (e.target.classList.contains('span-delete')) {
                e.stopPropagation();
                const annotationId = e.target.closest('.span-highlight').dataset.annotationId;
                this.deleteSpan(annotationId);
            }
        });
    }

    selectLabel(label, schema = null, targetField = null) {
        this.selectedLabel = label;
        this.selectedTargetField = targetField || '';
        if (schema) {
            this.setCurrentSchema(schema, 'selectLabel');
        }
    }

    /**
     * If a span schema has exactly one label, auto-select it so the user
     * can immediately start highlighting text without clicking the checkbox first.
     */
    autoSelectSingleLabel() {
        const spanForms = document.querySelectorAll('.annotation-form.span');
        for (const form of spanForms) {
            const checkboxes = form.querySelectorAll('input[type="checkbox"][for_span="true"]');
            if (checkboxes.length === 1 && !checkboxes[0].checked) {
                checkboxes[0].click();  // triggers changeSpanLabel via onclick
            }
        }
    }

    /**
     * Whether `schemaName` is pinned to a different field than `targetField`.
     *
     * A scheme with no `target_field` is unpinned and owns whatever it is
     * pointed at, so it never counts as belonging elsewhere.
     */
    schemaTargetsOtherField(schemaName, targetField) {
        if (!schemaName || !targetField) return false;
        const form = document.querySelector(
            `.annotation-form.span[data-schema-name="${CSS.escape(schemaName)}"]`);
        if (!form) return false;
        const owns = form.getAttribute('data-target-field') || '';
        return owns !== '' && owns !== targetField;
    }

    /**
     * A checked span-label checkbox belonging to the field being annotated.
     *
     * Prefers a scheme pinned to this field, then an unpinned scheme, and only
     * then anything checked at all -- which is what the single-scheme studies
     * this code was written against always resolved to.
     */
    findCheckedLabelFor(targetField) {
        const checked = Array.from(document.querySelectorAll(
            '.annotation-form.span input[type="checkbox"]:checked'));
        if (!checked.length) return null;
        if (!targetField) return checked[0];

        const owns = box => (box.getAttribute('data-target-field')
            || (box.closest('.annotation-form.span')
                && box.closest('.annotation-form.span')
                    .getAttribute('data-target-field'))
            || '');
        return checked.find(box => owns(box) === targetField)
            || checked.find(box => owns(box) === '')
            || checked[0];
    }

    getSelectedLabel(targetField) {
        // FIRST: Use the label set by selectLabel() if available
        // This is set by changeSpanLabel() when a checkbox is clicked,
        // and is more reliable than querying the DOM
        if (this.selectedLabel && this.currentSchema) {
            // ...unless the drag was in a field that scheme does not target.
            // With several span schemes the armed one is often not the one
            // that owns the field under the cursor, and the stored offsets
            // would then be right while the schema name was wrong.
            if (!targetField || !this.schemaTargetsOtherField(this.currentSchema,
                                                              targetField)) {
                return this.selectedLabel;
            }
        }

        // FALLBACK: a checked span checkbox.
        //
        // This used to take the first checked box in the DOCUMENT, across
        // every span scheme on the page. Span label checkboxes render checked
        // by default, so with more than one scheme every scheme is armed
        // before the annotator touches anything and "first" is just DOM order:
        // three spans drawn in three different fields all stored under the
        // first scheme, each with the correct target_field. The offsets were
        // right and the schema name was wrong, which is the combination that
        // makes the file look clean.
        //
        // Restricting to the scheme that owns the field being annotated is the
        // disambiguation the page already has -- `target_field` was correct
        // throughout.
        const checkedCheckbox = this.findCheckedLabelFor(targetField);

        if (checkedCheckbox) {
            // The owning form states its schema. Splitting the checkbox id on
            // "_" and calling everything before the last one the schema name
            // works only while no label contains an underscore, and the answer
            // is on the form either way.
            const form = checkedCheckbox.closest('.annotation-form.span');
            const declared = form && form.getAttribute('data-schema-name');

            const checkboxId = checkedCheckbox.id;
            const parts = checkboxId.split('_');
            if (parts.length >= 2) {
                const label = parts[parts.length - 1];
                const schemaName = declared || parts.slice(0, -1).join('_');

                // Update currentSchema to match the selected checkbox's schema
                if (schemaName) {
                    this.setCurrentSchema(schemaName, 'getSelectedLabel');
                }

                return label;
            }
            if (declared) {
                this.setCurrentSchema(declared, 'getSelectedLabel');
            }
            return checkedCheckbox.value;
        }

        return this.selectedLabel;
    }

    async loadAnnotations(instanceId) {
        try {
            const renderedId = this.renderedInstanceId();
            if (instanceId && instanceId === renderedId) {
                this.adoptInstanceId(instanceId);
            } else {
                const serverInstanceId = await this.fetchCurrentInstanceIdFromServer();
                if (serverInstanceId !== instanceId) {
                    instanceId = serverInstanceId;
                }
            }

            // Find the text content element - may be legacy #text-content or instance_display fields
            let textContent = document.getElementById('text-content');
            if (!textContent || textContent.closest('[style*="display: none"]')) {
                // Try instance_display span target fields
                const firstField = Object.keys(this.fieldStrategies)[0];
                if (firstField) {
                    textContent = document.getElementById(`text-content-${firstField}`);
                }
            }
            if (!instanceId) {
                // No instance (a phase page): there are no spans to load, and
                // asking for /api/spans/null only earned a 404.
                this.clearAllStateAndOverlays();
                this.renderSpans();
                return Promise.resolve();
            }

            const response = await fetch(`/api/spans/${instanceId}`);

            if (!response.ok) {
                if (response.status === 404) {
                    this.clearAllStateAndOverlays();
                    this.renderSpans();
                    return Promise.resolve();
                }
                throw new Error(`HTTP ${response.status}: ${response.statusText}`);
            }

            // Get response text first to debug JSON parsing issues
            const responseText = await response.text();
            let responseData;
            try {
                responseData = JSON.parse(responseText);
            } catch (jsonError) {
                console.error('[SpanManager] JSON parse error for /api/spans/', instanceId);
                console.error('[SpanManager] Response text (first 500 chars):', responseText.substring(0, 500));
                throw new Error(`JSON parse error: ${jsonError.message}`);
            }
            this.annotations = responseData;
            if (((responseData && responseData.spans) || []).some(s => s.prelabel)) {
                this.prelabelsOffered = true;
            }

            // Only update data-original-text on legacy #text-content, not on per-field elements
            // Per-field elements already have correct data-original-text from server rendering
            if (this.annotations && this.annotations.text && textContent) {
                const hasFieldStrategies = Object.keys(this.fieldStrategies).length > 0;
                if (!hasFieldStrategies) {
                    if (this.annotations.text_basis === 'dom') {
                        textContent.setAttribute('data-original-text', this.annotations.text);
                        textContent.setAttribute('data-offset-basis', 'dom');
                    } else {
                        const plainText = this.annotations.text.replace(/<[^>]*>/g, '').trim();
                        textContent.setAttribute('data-original-text', plainText);
                    }
                }
            }

            if (this.annotations.spans && this.annotations.spans.length > 0) {
                const firstSpan = this.annotations.spans[0];
                if (firstSpan.schema && !this.currentSchema) {
                    this.setCurrentSchema(firstSpan.schema, 'loadAnnotations');
                }
            }

            this.renderSpans();

            // Admin keyword highlights are decoration drawn over the spans. Not
            // awaited: the page's loading state waits on this method, and the
            // highlights were one more round trip in front of it. The loader
            // handles its own errors.
            this.keywordHighlightsLoaded = this.loadKeywordHighlights(instanceId);

        } catch (error) {
            console.error('[SpanManager] Error loading annotations:', error);
            throw error;
        }
    }

    getSpans() {
        return this.annotations?.spans || [];
    }

    /**
     * A stable colour for a label the server never assigned one to.
     *
     * Codes minted at runtime (codebook `open` mode) are not in /api/colors,
     * and every one of them used to come back as the same default purple —
     * so in an open-coding project, where minting codes IS the workflow, every
     * new code highlighted identically and its palette chip had no colour at
     * all. codebook.js already assumed this existed ("color is hash-derived in
     * SpanManager (getSpanColor)"); it did not.
     *
     * Hash-derived rather than counter-derived so the same code gets the same
     * colour for every annotator and after every reload, matching how the
     * server assigns colours from the same palette.
     *
     * @returns {string} an "(r, g, b)" triple, the shape /api/colors uses
     */
    paletteColorFor(label) {
        return paletteColorFor(label);
    }

    getSpanColor(label) {
        // Diagnostic logging for color lookup failures
        if (!this.currentSchema) {
            console.warn(`[SpanManager] getSpanColor: No currentSchema set for label '${label}'. Using fallback color.`);
            return `rgba${this.paletteColorFor(label).replace(')', ', 0.15)')}`;
        }

        if (!this.colors || Object.keys(this.colors).length === 0) {
            console.warn(`[SpanManager] getSpanColor: Colors not loaded for label '${label}'. Using fallback color.`);
            return `rgba${this.paletteColorFor(label).replace(')', ', 0.15)')}`;
        }

        if (!this.colors[this.currentSchema]) {
            console.warn(`[SpanManager] getSpanColor: Schema '${this.currentSchema}' not found in colors. Available schemas: ${Object.keys(this.colors).join(', ')}. Using fallback color.`);
            return `rgba${this.paletteColorFor(label).replace(')', ', 0.15)')}`;
        }

        const schemaColors = this.colors[this.currentSchema];
        if (!schemaColors[label]) {
            // Not a failure: codes minted at runtime are never in /api/colors.
            return `rgba${this.paletteColorFor(label).replace(')', ', 0.15)')}`;
        }

        const color = schemaColors[label];
        if (color.startsWith('(')) {
            return `rgba${color.replace(')', ', 0.15)')}`;
        }
        return color;
    }

    clearAllStateAndOverlays() {
        // Clear legacy overlay container
        const spanOverlays = document.getElementById('span-overlays');
        if (spanOverlays) {
            const regularOverlays = spanOverlays.querySelectorAll('.span-overlay-pure:not(.span-overlay-ai)');
            regularOverlays.forEach(overlay => overlay.remove());
        }

        // Clear per-field overlay containers (multi-span mode)
        for (const fieldKey of Object.keys(this.fieldStrategies)) {
            const fieldOverlays = document.getElementById(`span-overlays-${fieldKey}`);
            if (fieldOverlays) {
                const regularOverlays = fieldOverlays.querySelectorAll('.span-overlay-pure:not(.span-overlay-ai)');
                regularOverlays.forEach(overlay => overlay.remove());
            }
        }

        this.annotations = { spans: [] };
        // Don't clear currentSchema - keep it for consistency
    }

    /**
     * Draw the overlays, then say so.
     *
     * The event-annotation widget renders its list of saved events before the
     * overlays exist, so looking an argument's text up by span id returned null
     * and every argument printed as "?" on any revisit or reload. Nothing
     * re-rendered the list once the spans arrived, because nothing announced
     * that they had. Anyone downstream of a span restore needs this signal;
     * polling for overlays is the alternative and it is worse.
     */
    renderSpans() {
        this.renderSpansNow();
        document.dispatchEvent(new CustomEvent('potato:spansRendered', {
            detail: {schema: this.currentSchema},
        }));
    }

    renderSpansNow() {
        const hasFieldStrategies = Object.keys(this.fieldStrategies).length > 0;

        if (hasFieldStrategies) {
            // Multi-field mode: clear and render per-field
            for (const fieldKey of Object.keys(this.fieldStrategies)) {
                const overlaysEl = document.getElementById(`span-overlays-${fieldKey}`);
                if (overlaysEl) {
                    const regularOverlays = overlaysEl.querySelectorAll('.span-overlay-pure:not(.span-overlay-ai)');
                    regularOverlays.forEach(overlay => overlay.remove());
                }
            }

            const spans = this.getSpans();
            if (!spans || spans.length === 0) return;

            const untargetedField = this.fieldForUntargetedSpans();
            const sortedSpans = [...spans].sort((a, b) => a.start - b.start);
            sortedSpans.forEach((span, index) => {
                const fieldKey = span.target_field || untargetedField;
                const strategy = this.fieldStrategies[fieldKey] || this.positioningStrategy;
                const overlaysEl = document.getElementById(`span-overlays-${fieldKey}`) || document.getElementById('span-overlays');
                if (strategy && overlaysEl) {
                    this.renderSpanOverlay(span, index, null, overlaysEl, strategy);
                }
            });

            for (const fieldKey of Object.keys(this.fieldStrategies)) {
                this.applyControlCompaction(
                    document.getElementById(`span-overlays-${fieldKey}`));
            }
        } else {
            // Legacy single-field mode
            const textContent = document.getElementById('text-content');
            const spanOverlays = document.getElementById('span-overlays');

            if (!textContent || !spanOverlays) {
                return;
            }

            // Clear existing regular overlays (preserve AI spans)
            const regularOverlays = spanOverlays.querySelectorAll('.span-overlay-pure:not(.span-overlay-ai)');
            regularOverlays.forEach(overlay => overlay.remove());

            const spans = this.getSpans();
            if (!spans || spans.length === 0) {
                return;
            }

            const sortedSpans = [...spans].sort((a, b) => a.start - b.start);
            sortedSpans.forEach((span, index) => {
                this.renderSpanOverlay(span, index, textContent, spanOverlays);
            });
            this.applyControlCompaction(spanOverlays);
        }
    }

    /**
     * The field a span with no `target_field` is drawn on, or '' for none.
     *
     * Such a span indexes the item's text (`text_key`), the text the hidden
     * legacy `#text-content` holds. On an `instance_display` page there is
     * no `#span-overlays` for it, so it was drawn nowhere: a span stored
     * without a field (a prelabel, an import, an API write, or one made
     * before the field was marked `span_target`) was in the data and absent
     * from the page. It goes on the span-target field showing that same
     * text, whose offsets are then the same offsets; never on a field that
     * shows anything else.
     */
    fieldForUntargetedSpans() {
        if (document.getElementById('span-overlays')) return '';
        const legacy = document.getElementById('text-content');
        const itemText = legacy && legacy.getAttribute('data-original-text');
        if (!itemText) return '';
        for (const [fieldKey, strategy] of Object.entries(this.fieldStrategies)) {
            if (strategy && typeof strategy.getCanonicalText === 'function' &&
                    strategy.getCanonicalText() === itemText &&
                    document.getElementById(`span-overlays-${fieldKey}`)) {
                return fieldKey;
            }
        }
        return '';
    }

    /**
     * Decide which label chips have to collapse to a dot.
     *
     * Chips sit in the gutter above the text they label, anchored at the span's
     * start. Overlapping codes therefore pile up in the same strip: five codes
     * on one sentence rendered five wide black chips across it, and the text
     * underneath was unreadable. Overlapping codes are not an edge case in
     * qualitative work — they are the point of it.
     *
     * The first chip in any collision keeps its text; the rest become colour
     * dots that name themselves on hover and focus. Pure function over boxes so
     * it can be tested without a layout engine.
     *
     * @param {Array<{left:number,right:number,top:number,bottom:number}>} boxes
     *        chip rectangles, in render order
     * @returns {boolean[]} true where that chip must collapse
     */
    static planControlCompaction(boxes) {
        const kept = [];
        const hits = (a, b) => !(a.right <= b.left || a.left >= b.right ||
                                 a.bottom <= b.top || a.top >= b.bottom);
        return (boxes || []).map((box) => {
            if (!box) return false;
            if (kept.some((k) => hits(k, box))) return true;
            kept.push(box);
            return false;
        });
    }

    /**
     * How far right each collapsed dot must move to clear the kept chips.
     *
     * A dot stays at its span's start, which is inside the chip it collided
     * with whenever the two spans start close together ("alice works": the
     * dot for "works" landed on the delete button of the chip for "alice").
     * Drawn later, the dot sat on top of that button, so the kept span could
     * not be removed. Each dot moves just past any kept chip it overlaps.
     *
     * @param {Array} boxes   chip rectangles as measured expanded, in render order
     * @param {boolean[]} compact  planControlCompaction()'s answer for them
     * @param {Array} dotBoxes  each collapsed chip's rectangle once collapsed
     *        (null for a kept one)
     * @returns {number[]} px to add to each chip's left (0 for most)
     */
    static planCompactNudges(boxes, compact, dotBoxes) {
        const GAP = 2;
        const hits = (a, b) => !(a.right <= b.left || a.left >= b.right ||
                                 a.bottom <= b.top || a.top >= b.bottom);
        const kept = (boxes || []).filter((b, i) => b && !(compact || [])[i]);
        return (boxes || []).map((_, i) => {
            const dot = (dotBoxes || [])[i];
            if (!(compact || [])[i] || !dot) return 0;
            let dx = 0;
            for (let pass = 0; pass <= kept.length; pass++) {
                const moved = {left: dot.left + dx, right: dot.right + dx,
                               top: dot.top, bottom: dot.bottom};
                const blocker = kept.find((k) => hits(k, moved));
                if (!blocker) break;
                dx = blocker.right + GAP - dot.left;
            }
            return dx;
        });
    }

    /**
     * Open a gutter above each line when chips are being drawn into it.
     *
     * Applied to the text container rather than baked into the stylesheet so a
     * span task that has switched labels off keeps the tighter line spacing.
     */
    applyLabelGutter() {
        const showLabels = !document.querySelector(
            '.annotation-form.span[data-show-span-labels="false"]');
        const containers = [document.getElementById('instance-text')]
            .concat(Array.from(document.querySelectorAll('[id^="text-content-"]')));
        containers.forEach((el) => {
            if (el) el.classList.toggle('span-labels-on', showLabels);
        });
    }

    /** Measure the rendered chips and collapse the ones that collide. */
    applyControlCompaction(overlaysEl) {
        if (!overlaysEl) return;
        const controls = Array.from(
            overlaysEl.querySelectorAll('.span-controls'));
        if (controls.length < 2) {
            controls.forEach((c) => c.classList.remove('is-compact'));
            return;
        }
        // Measure everything expanded first, or an earlier collapse changes
        // the boxes the later ones are compared against.
        controls.forEach((c) => {
            c.classList.remove('is-compact');
            if (c.dataset.baseLeft !== undefined) c.style.left = c.dataset.baseLeft;
        });
        const boxes = controls.map((c) => c.getBoundingClientRect());
        const compact = SpanManager.planControlCompaction(boxes);
        compact.forEach((isCompact, i) => {
            controls[i].classList.toggle('is-compact', isCompact);
        });
        const dots = controls.map((c, i) => (compact[i] ? c.getBoundingClientRect() : null));
        SpanManager.planCompactNudges(boxes, compact, dots).forEach((dx, i) => {
            if (!dx) return;
            const c = controls[i];
            if (c.dataset.baseLeft === undefined) c.dataset.baseLeft = c.style.left;
            c.style.left = `${(parseFloat(c.dataset.baseLeft) || 0) + dx}px`;
        });
    }

    renderSpanOverlay(span, layerIndex, textContent, spanOverlays, strategy = null) {
        const activeStrategy = strategy || this.positioningStrategy;
        if (!activeStrategy || !activeStrategy.isInitialized) {
            return;
        }

        // Use getPositionsFromOffsets (offset-based) instead of getTextPositions (text-search-based)
        // This is critical for multi-field mode where the API might return text from the wrong field
        const positions = activeStrategy.getPositionsFromOffsets(span.start, span.end);
        if (!positions || positions.length === 0) {
            return;
        }

        const color = this.getSpanColor(span.label);
        const overlay = activeStrategy.createOverlay(span, positions, {
            isAiSpan: false,
            color: color
        });

        if (overlay) {
            spanOverlays.appendChild(overlay);
        }
    }

    /**
     * The display field a selection was made in, or '' when there is no
     * per-field container (a single-field page).
     */
    fieldOfSelection(selection) {
        if (!selection || !selection.rangeCount) return '';
        const startNode = selection.getRangeAt(0).startContainer;
        const el = startNode.nodeType === Node.TEXT_NODE
            ? startNode.parentElement : startNode;
        const container = el ? el.closest('[id^="text-content-"]') : null;
        return container ? container.id.replace('text-content-', '') : '';
    }

    /**
     * span_units: the units the scheme's selections snap to on the text the
     * strategy indexes, or null. Resolved once per item text.
     */
    unitsFor(schema, strategy) {
        if (!schema || !strategy || typeof strategy.getCanonicalText !== 'function') return null;
        const form = Array.from(document.querySelectorAll('form.annotation-form.span[data-span-units]'))
            .find(f => f.getAttribute('data-schema-name') === schema);
        const raw = form && form.getAttribute('data-span-units');
        if (!raw) return null;
        const text = strategy.getCanonicalText();
        const key = raw + '\u0000' + text;
        if (!this._spanUnitCache) this._spanUnitCache = new Map();
        if (!this._spanUnitCache.has(key)) {
            let spec = null;
            try { spec = JSON.parse(raw); } catch (e) { spec = null; }
            const units = spanResolveUnits(spec, text);
            if (!units) {
                console.warn('[SpanManager] span_units for ' + schema +
                    ' do not fit the text on this item; selections are not snapped');
            }
            if (this._spanUnitCache.size > 50) this._spanUnitCache.clear();
            this._spanUnitCache.set(key, units);
        }
        return this._spanUnitCache.get(key);
    }

    handleTextSelection(event) {
        const selection = window.getSelection();

        spanCoreDebugWarn('[SpanManager] handleTextSelection ENTRY: rangeCount=' + selection.rangeCount + ' isCollapsed=' + selection.isCollapsed + ' selectedLabel=' + this.selectedLabel + ' currentSchema=' + this.currentSchema);

        if (!selection.rangeCount) {
            return;
        }
        // A click with no drag selects nothing, except on a scheme with
        // span_units, where it picks the unit under the pointer (checked
        // once the scheme and field are known, below).
        const isClick = selection.isCollapsed;
        if (isClick && !(event && event.type === 'mouseup')) {
            return;
        }

        // Which field the drag landed in, BEFORE asking which label is armed.
        // The label lookup needs it to pick the scheme that owns this field,
        // and the detection below used to run afterwards -- so the lookup had
        // to guess, and guessed the first checked box in the document.
        const selectionField = this.fieldOfSelection(selection);

        const selectedLabel = this.getSelectedLabel(selectionField);
        if (!selectedLabel) {
            spanCoreDebugWarn('[SpanManager] handleTextSelection: no selectedLabel, returning');
            return;
        }

        // Check if Ctrl/Cmd key is held for discontinuous span mode
        const isDiscontinuousMode = event && (event.ctrlKey || event.metaKey);

        // Check if discontinuous spans are allowed for current schema
        const schemaForm = document.querySelector(`.annotation-form.span[data-allow-discontinuous="true"]`);
        const allowDiscontinuous = schemaForm !== null;

        // Detect which field the selection is in and pick the right positioning strategy
        let targetField = this.selectedTargetField || '';
        let strategy = this.positioningStrategy;
        let overlaysContainer = document.getElementById('span-overlays');

        const hasFieldStrategies = Object.keys(this.fieldStrategies).length > 0;
        spanCoreDebugWarn('[SpanManager] handleTextSelection: fieldStrategies=', Object.keys(this.fieldStrategies), 'selectedLabel=', selectedLabel);

        if (selection.rangeCount > 0) {
            const startNode = selection.getRangeAt(0).startContainer;
            const el = startNode.nodeType === Node.TEXT_NODE ? startNode.parentElement : startNode;
            const textContentEl = el ? el.closest('[id^="text-content-"]') : null;
            spanCoreDebugWarn('[SpanManager] handleTextSelection: textContentEl=', textContentEl?.id, 'el=', el?.id || el?.className);
            if (textContentEl) {
                const fieldKey = textContentEl.id.replace('text-content-', '');
                if (fieldKey && this.fieldStrategies[fieldKey]) {
                    targetField = fieldKey;
                    strategy = this.fieldStrategies[fieldKey];
                    overlaysContainer = document.getElementById(`span-overlays-${fieldKey}`);
                }
            }
        }

        if (!strategy || !strategy.isInitialized) {
            spanCoreDebugWarn('[SpanManager] handleTextSelection: strategy not ready, targetField=' + targetField);
            return;
        }

        const snapUnits = this.unitsFor(this.currentSchema, strategy);
        if (isClick) {
            const target = event && event.target;
            const onOverlay = target && target.closest &&
                target.closest('.span-overlay, .span-overlay-pure, .span-delete, .span-delete-btn, .span-label');
            if (!snapUnits || onOverlay ||
                    !(strategy.container && strategy.container.contains(selection.anchorNode))) {
                return;
            }
        }

        spanCoreDebugWarn('[SpanManager] handleTextSelection: using strategy for field=' + targetField + ' container=' + (strategy.container ? strategy.container.id : 'NULL') + ' overlays=' + (overlaysContainer ? overlaysContainer.id : 'NULL'));

        // Handle discontinuous span extension (Ctrl/Cmd+click with existing active span)
        if (isDiscontinuousMode && allowDiscontinuous && this.activeDiscontinuousSpan) {
            // Only allow extending if same label and schema
            if (this.activeDiscontinuousSpan.label === selectedLabel &&
                this.activeDiscontinuousSpan.schema === this.currentSchema) {
                this.addDiscontinuousPart(selection, strategy, overlaysContainer);
                selection.removeAllRanges();
                return;
            }
        }

        // Get color BEFORE creating the overlay so it's created with the correct color
        const color = this.getSpanColor(selectedLabel);

        // Pass color to createSpanFromSelection so overlay is created with correct color
        const result = strategy.createSpanFromSelection(selection, {
            color: color,
            snapUnits: snapUnits
        });
        if (!result) {
            // Warn, not debug-warn. A refused selection produces no span and
            // no message, and the annotator's only evidence is that nothing
            // happened -- which reads as a slip of the mouse rather than a
            // refusal. Debug logging is off in every real deployment, so this
            // was invisible in exactly the cases where it mattered.
            console.warn('[SpanManager] The selection was not turned into a span',
                {
                    field: targetField,
                    label: selectedLabel,
                    schema: this.currentSchema,
                    selected: String(selection).slice(0, 60),
                });
            return;
        }

        const { span, overlay } = result;
        span.label = selectedLabel;
        span.schema = this.currentSchema;
        span.target_field = targetField;
        span.additional_parts = []; // Initialize for discontinuous support

        // Generate deterministic ID matching server format: {schema}_{label}_{start}_{end},
        // with the field inserted when the span sits in an instance_display
        // field. Without it, the same label at the same offsets in two fields
        // got one id: deleting either removed both, and span_link could not
        // pick the second (its toggle saw the first again).
        // This ensures span IDs are stable across page reloads
        const oldId = span.id;
        span.id = targetField
            ? `${this.currentSchema}_${selectedLabel}_${targetField}_${span.start}_${span.end}`
            : `${this.currentSchema}_${selectedLabel}_${span.start}_${span.end}`;
        console.log(`[SpanManager] Generated deterministic span ID: ${span.id} (was ${oldId})`);

        if (overlay) {
            // Update overlay's data-annotation-id to match the new deterministic ID
            overlay.dataset.annotationId = span.id;
            // Update the label text to match the selected label
            const label = overlay.querySelector('.span-label');
            if (label) {
                label.textContent = selectedLabel;
            }

            // Add discontinuous indicator if enabled
            if (allowDiscontinuous) {
                overlay.classList.add('discontinuous-enabled');
                overlay.dataset.discontinuousEnabled = 'true';
            }

            // Append the overlay to the correct container
            if (overlaysContainer) {
                overlaysContainer.appendChild(overlay);
                spanCoreDebugWarn('[SpanManager] handleTextSelection: overlay appended to ' + overlaysContainer.id + ' for field=' + targetField);
            } else {
                spanCoreDebugWarn('[SpanManager] handleTextSelection: no overlaysContainer for field=' + targetField);
            }
        }

        // Add span to local state
        if (!this.annotations.spans) {
            this.annotations.spans = [];
        }
        this.annotations.spans.push(span);

        // If discontinuous mode is enabled, set this as the active span for extension
        if (allowDiscontinuous && isDiscontinuousMode) {
            this.activeDiscontinuousSpan = span;
            console.log('[SpanManager] Set active discontinuous span:', span.id);
        } else {
            // Clear active span if not in discontinuous mode
            this.activeDiscontinuousSpan = null;
        }

        // A new span starts with its label's declared attribute defaults,
        // and opens the attribute panel when a required one is still unset.
        const spanAttributes = window.SpanAttributes;
        if (spanAttributes) {
            const defaults = spanAttributes.defaultsFor(span.schema, span.label);
            if (defaults) span.attributes = defaults;
        }
        const saved = this.saveSpan(span);
        if (spanAttributes) {
            saved.then(() => spanAttributes.afterCreate(span.id, span.schema));
        }
        selection.removeAllRanges();
    }

    /**
     * Add an additional part to the active discontinuous span.
     * @param {Selection} selection - The current text selection
     * @param {UnifiedPositioningStrategy} strategy - The positioning strategy to use
     * @param {Element} overlaysContainer - The container for span overlays
     */
    addDiscontinuousPart(selection, strategy, overlaysContainer) {
        if (!this.activeDiscontinuousSpan) {
            console.warn('[SpanManager] addDiscontinuousPart: no active discontinuous span');
            return;
        }

        // Get the offsets for the new selection
        let offsets = strategy.getOffsetsFromSelection(selection);
        if (!offsets) {
            console.warn('[SpanManager] addDiscontinuousPart: could not get offsets');
            return;
        }

        let selectedText = selection.toString().trim();
        const snapUnits = this.unitsFor(this.activeDiscontinuousSpan.schema, strategy);
        if (snapUnits) {
            const snapped = spanSnapToUnits(snapUnits, offsets.start, offsets.end);
            if (!snapped) return;
            offsets = snapped;
            const basis = strategy.getCanonicalText();
            selectedText = basis.slice(spanCodePointToUtf16(basis, offsets.start),
                                       spanCodePointToUtf16(basis, offsets.end));
        }
        const newPart = {
            start: offsets.start,
            end: offsets.end,
            text: selectedText
        };

        // Check for overlap with existing parts
        const allParts = [
            { start: this.activeDiscontinuousSpan.start, end: this.activeDiscontinuousSpan.end },
            ...(this.activeDiscontinuousSpan.additional_parts || [])
        ];

        for (const part of allParts) {
            if (newPart.start < part.end && newPart.end > part.start) {
                console.warn('[SpanManager] addDiscontinuousPart: new part overlaps with existing part');
                return;
            }
        }

        // Add the new part
        if (!this.activeDiscontinuousSpan.additional_parts) {
            this.activeDiscontinuousSpan.additional_parts = [];
        }
        this.activeDiscontinuousSpan.additional_parts.push(newPart);

        // Sort parts by start position
        this.activeDiscontinuousSpan.additional_parts.sort((a, b) => a.start - b.start);

        console.log('[SpanManager] Added discontinuous part:', newPart, 'to span:', this.activeDiscontinuousSpan.id);

        // Create overlay for the new part
        const color = this.getSpanColor(this.activeDiscontinuousSpan.label);
        const positions = strategy.getPositionsFromOffsets(newPart.start, newPart.end);

        if (positions && positions.length > 0) {
            const partOverlay = this.createDiscontinuousPartOverlay(
                this.activeDiscontinuousSpan,
                newPart,
                positions,
                color
            );
            if (partOverlay && overlaysContainer) {
                overlaysContainer.appendChild(partOverlay);
            }
        }

        // Save the updated span
        this.saveSpanWithParts(this.activeDiscontinuousSpan);
    }

    /**
     * Create an overlay for a discontinuous span part.
     * Uses a dashed border to visually connect it to the parent span.
     */
    createDiscontinuousPartOverlay(parentSpan, part, positions, color) {
        const HORIZONTAL_PADDING = 3;
        const VERTICAL_PADDING = 2;

        const overlay = document.createElement('div');
        overlay.className = 'span-overlay-pure discontinuous-part';
        overlay.dataset.annotationId = parentSpan.id;
        overlay.dataset.parentSpanId = parentSpan.id;
        overlay.dataset.partStart = part.start;
        overlay.dataset.partEnd = part.end;
        overlay.dataset.label = parentSpan.label;
        overlay.dataset.isDiscontinuousPart = 'true';

        overlay.style.position = 'absolute';
        overlay.style.top = '0';
        overlay.style.left = '0';
        overlay.style.pointerEvents = 'none';
        overlay.style.zIndex = OVERLAY_Z_INDEX.USER_SPAN;

        positions.forEach((pos) => {
            const segment = document.createElement('div');
            segment.className = 'span-highlight-segment discontinuous-segment';
            segment.style.position = 'absolute';
            segment.style.left = `${pos.x - HORIZONTAL_PADDING}px`;
            segment.style.top = `${pos.y - VERTICAL_PADDING}px`;
            segment.style.width = `${pos.width + 2 * HORIZONTAL_PADDING}px`;
            segment.style.height = `${pos.height + 2 * VERTICAL_PADDING}px`;
            segment.style.backgroundColor = spanFillColour(color);
            segment.style.border = `2px dashed ${spanEdgeColour(color)}`;
            segment.style.borderRadius = '4px';
            segment.style.pointerEvents = 'none';
            overlay.appendChild(segment);
        });

        // Add a small label indicating this is part of a discontinuous span
        if (positions.length > 0) {
            const label = document.createElement('div');
            label.className = 'span-label discontinuous-label';
            label.textContent = `+ ${parentSpan.label}`;
            label.style.position = 'absolute';
            label.style.left = `${positions[0].x - HORIZONTAL_PADDING}px`;
            label.style.top = `${Math.max(0, positions[0].y - VERTICAL_PADDING - 18)}px`;
            label.style.backgroundColor = 'rgba(0, 0, 0, 0.7)';
            label.style.color = 'white';
            label.style.padding = '1px 4px';
            label.style.borderRadius = '3px';
            label.style.fontSize = '10px';
            label.style.fontWeight = '500';
            label.style.whiteSpace = 'nowrap';
            label.style.pointerEvents = 'auto';
            overlay.appendChild(label);
        }

        return overlay;
    }

    /**
     * Save a span with additional parts (discontinuous span).
     */
    /**
     * Store the prelabel spans still on the item as this annotator's.
     *
     * /api/spans hands over a model's (or an import's) spans, flagged
     * `prelabel`, while the annotator has none of their own here. They are
     * shown and editable but not stored, so an untouched prelabel is saved
     * on Next, as every other type's is; and before a span of the
     * annotator's own is saved, because the reload after that save returns
     * only stored spans and would drop them.
     */
    async commitPrelabels() {
        const spans = (this.annotations && this.annotations.spans) || [];
        const pending = spans.filter(s => s.prelabel);
        if (!pending.length || !this.currentInstanceId) {
            return;
        }
        const bySchema = {};
        for (const span of pending) {
            const schema = span.schema || this.currentSchema;
            (bySchema[schema] = bySchema[schema] || []).push({
                name: span.label, start: span.start, end: span.end,
                title: span.title || span.label, value: 1,
                target_field: span.target_field || '', span_id: span.id,
                // A model's proposed attributes go with its span.
                ...SpanManager.attributesPayload(span)
            });
        }
        for (const [schema, state] of Object.entries(bySchema)) {
            const response = await fetch('/updateinstance', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({type: 'span', schema: schema, state: state,
                                      instance_id: this.currentInstanceId})
            });
            if (!response.ok) {
                console.error('[SpanManager] Failed to save prelabel spans:',
                              await response.text());
                return;
            }
        }
        pending.forEach(s => { s.prelabel = false; });
    }

    /**
     * Before the annotator's first edit is stored: store every prelabel on
     * the item, links and events included (annotation.js), or this one's
     * spans where that is not loaded.
     */
    async takeOverPrelabels() {
        if (typeof window.commitAllPrelabels === 'function') {
            await window.commitAllPrelabels();
        } else {
            await this.commitPrelabels();
        }
    }

    async saveSpanWithParts(span) {
        await this.takeOverPrelabels();
        try {
            const postData = {
                type: "span",
                schema: span.schema || this.currentSchema,
                state: [{
                    name: span.label,
                    start: span.start,
                    end: span.end,
                    title: span.label,
                    value: 1,
                    target_field: span.target_field || '',
                    additional_parts: span.additional_parts || [],
                    span_id: span.id,  // Send the deterministic ID to server
                    ...SpanManager.attributesPayload(span)
                }],
                instance_id: this.currentInstanceId
            };

            const response = await fetch('/updateinstance', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(postData)
            });

            if (response.ok) {
                console.log('[SpanManager] Saved discontinuous span with parts:', span.additional_parts);
                // Don't reload annotations immediately to preserve UI state during discontinuous mode
            } else {
                console.error('[SpanManager] Failed to save discontinuous span:', await response.text());
            }
        } catch (error) {
            console.error('[SpanManager] Error saving discontinuous span:', error);
        }
    }

    /**
     * Clear the active discontinuous span (e.g., when clicking elsewhere or selecting a different label).
     */
    clearActiveDiscontinuousSpan() {
        if (this.activeDiscontinuousSpan) {
            console.log('[SpanManager] Clearing active discontinuous span:', this.activeDiscontinuousSpan.id);
            this.activeDiscontinuousSpan = null;
        }
    }

    async saveSpan(span) {
        await this.takeOverPrelabels();
        try {
            const spanState = {
                name: span.label,
                start: span.start,
                end: span.end,
                title: span.label,
                value: 1,
                target_field: span.target_field || '',
                span_id: span.id  // Send the deterministic ID to server
            };

            // Include additional_parts for discontinuous spans
            if (span.additional_parts && span.additional_parts.length > 0) {
                spanState.additional_parts = span.additional_parts;
            }
            Object.assign(spanState, SpanManager.attributesPayload(span));

            const postData = {
                type: "span",
                schema: span.schema || this.currentSchema,
                state: [spanState],
                instance_id: this.currentInstanceId
            };

            const response = await fetch('/updateinstance', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(postData)
            });

            if (response.ok) {
                await this.loadAnnotations(this.currentInstanceId);
            } else {
                console.error('[SpanManager] Failed to save span:', await response.text());
            }
        } catch (error) {
            console.error('[SpanManager] Error saving span:', error);
        }
    }

    /**
     * `{attributes}` for a span's save payload, or `{}` when the span has
     * none to send. Absent means "keep what is stored"; the server replaces
     * the stored values only when the key is present.
     */
    static attributesPayload(span) {
        const values = span && span.attributes;
        if (!values || typeof values !== 'object' || Array.isArray(values)) return {};
        return { attributes: { ...values } };
    }

    /**
     * Store an edited span's attributes. The span is resent with the same id
     * and offsets, so the server updates the span it has rather than adding
     * one. Not followed by a reload: the panel the annotator is typing in
     * stays as it is, and the chip was already redrawn locally.
     *
     * Saves are chained so that two quick edits arrive in order.
     */
    saveSpanAttributes(span) {
        const post = async () => {
            // A model's span becomes the annotator's when they edit it, with
            // the other prelabels on the item, as for any other first edit.
            await this.takeOverPrelabels();
            const postData = {
                type: "span",
                schema: span.schema || this.currentSchema,
                state: [{
                    name: span.label,
                    start: span.start,
                    end: span.end,
                    title: span.label,
                    value: 1,
                    target_field: span.target_field || '',
                    span_id: span.id,
                    attributes: { ...(span.attributes || {}) },
                    ...(span.additional_parts && span.additional_parts.length
                        ? { additional_parts: span.additional_parts } : {})
                }],
                instance_id: this.currentInstanceId
            };
            const response = await fetch('/updateinstance', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(postData)
            });
            if (!response.ok) {
                throw new Error(`HTTP ${response.status}`);
            }
            return true;
        };
        this.attributeSaves = (this.attributeSaves || Promise.resolve())
            .catch(() => false)
            .then(post);
        return this.attributeSaves;
    }

    async deleteSpan(spanId) {
        const span = this.annotations.spans?.find(s => s.id === spanId);

        // Immediately remove the overlay from DOM for instant visual feedback
        // This ensures overlay is removed even if server reload has issues
        // Search in all possible overlay containers (main and field-specific)
        const selector = `.span-overlay-pure[data-annotation-id="${spanId}"]`;

        // Remove from main span-overlays container
        const spanOverlays = document.getElementById('span-overlays');
        if (spanOverlays) {
            const overlayToRemove = spanOverlays.querySelector(selector);
            if (overlayToRemove) {
                overlayToRemove.remove();
            }
        }

        // Also search in field-specific overlay containers
        document.querySelectorAll('[id^="span-overlays-"]').forEach(container => {
            const overlayToRemove = container.querySelector(selector);
            if (overlayToRemove) {
                overlayToRemove.remove();
            }
        });

        // Also search anywhere in the document as a fallback
        const anyOverlay = document.querySelector(selector);
        if (anyOverlay) {
            anyOverlay.remove();
        }

        // Also remove from local state immediately
        if (this.annotations.spans) {
            this.annotations.spans = this.annotations.spans.filter(s => s.id !== spanId);
        }

        if (!span || span.prelabel) {
            // Even if span not found in state, we already removed the overlay
            // visually. A prelabel span was never stored, so there is nothing
            // to delete on the server; the rest stay pending.
            return;
        }

        try {
            const postData = {
                type: "span",
                schema: span.schema || this.currentSchema,
                state: [{
                    // The id picks this span out; without it every span with
                    // the same label and offsets in another field was deleted too.
                    id: span.id,
                    target_field: span.target_field || null,
                    name: span.label,
                    start: span.start,
                    end: span.end,
                    title: span.label,
                    value: null
                }],
                instance_id: this.currentInstanceId
            };

            const response = await fetch('/updateinstance', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(postData)
            });

            if (response.ok) {
                // Reload to sync with server state
                await this.loadAnnotations(this.currentInstanceId);
            } else {
                console.error('[SpanManager] Failed to delete span:', await response.text());
                // Reload anyway to get correct state from server
                await this.loadAnnotations(this.currentInstanceId);
            }
        } catch (error) {
            console.error('[SpanManager] Error deleting span:', error);
            // Reload to ensure UI matches server state
            await this.loadAnnotations(this.currentInstanceId);
        }
    }

    onInstanceChange(newInstanceId) {
        // Clear AI spans and keyword highlights on instance change
        this.clearAiSpans();
        this.clearKeywordHighlights();

        if (newInstanceId && newInstanceId !== this.currentInstanceId) {
            this.clearAllStateAndOverlays();
            this.currentInstanceId = newInstanceId;
            this.loadAnnotations(newInstanceId);
        }
    }

    calculateOverlapDepths(spans) {
        if (!spans || spans.length === 0) return [];

        const result = spans.map(span => ({
            span,
            depth: 0,
            heightMultiplier: 1.0
        }));

        for (let i = 0; i < spans.length; i++) {
            let maxOverlap = 0;
            for (let j = 0; j < i; j++) {
                if (spans[j].end > spans[i].start && spans[j].start < spans[i].end) {
                    maxOverlap = Math.max(maxOverlap, result[j].depth + 1);
                }
            }
            result[i].depth = maxOverlap;
            result[i].heightMultiplier = 1.0 / (maxOverlap + 1);
        }

        return result;
    }

    applyOverlapStyling(spanElements, overlapData) {
        spanElements.forEach((element, index) => {
            if (overlapData[index]) {
                const { depth, heightMultiplier } = overlapData[index];
                element.style.setProperty('--overlap-depth', depth);
                element.style.setProperty('--height-multiplier', heightMultiplier);
            }
        });
    }

    // ==================== KEYWORD HIGHLIGHT METHODS ====================

    /**
     * Load admin-defined keyword highlights for the current instance.
     * These are displayed using the same visual system as AI keyword suggestions
     * (bounding boxes around keywords).
     */
    async loadKeywordHighlights(instanceId) {
        try {
            const response = await fetch(`/api/keyword_highlights/${instanceId}`);

            if (!response.ok) {
                if (response.status === 404) {
                    return;
                }
                throw new Error(`HTTP ${response.status}: ${response.statusText}`);
            }

            const data = await response.json();
            const keywords = data.keywords || [];

            if (keywords.length === 0) {
                return;
            }

            this.insertKeywordHighlights(keywords);

        } catch (error) {
            if (this.pageUnloading && error instanceof TypeError) return;
            console.error('[SpanManager] Error loading keyword highlights:', error);
        }
    }

    /**
     * Insert admin keyword highlights using the same visual system as AI spans.
     * @param {Array} keywords - Array of keyword objects with {label, start, end, text, reasoning, schema, color}
     */
    /**
     * @param {Array} keywords
     * @param {number} attempt  retry counter; see the readiness check below
     */
    insertKeywordHighlights(keywords, attempt = 0) {
        if (!keywords || !Array.isArray(keywords) || keywords.length === 0) {
            return;
        }

        // The first call can arrive before the field strategies have finished
        // initializing (they await fonts), so "not ready" is the normal state
        // for a moment on every load, not a fault. Retry a few times and warn
        // only once it is clear the page will never be ready -- a warning that
        // fires on every healthy load is one nobody reads.
        const LAST_ATTEMPT = 8;
        const RETRY_MS = 150;
        const target = this.overlayTargetFor(
            keywords[0] && keywords[0].target_field);
        if (!target || !target.strategy || !target.strategy.isInitialized) {
            if (attempt < LAST_ATTEMPT) {
                setTimeout(() => this.insertKeywordHighlights(keywords, attempt + 1),
                           RETRY_MS);
                return;
            }
            console.warn('[SpanManager] Gave up drawing ' + keywords.length +
                ' keyword highlight(s): no initialized span overlay container ' +
                'on this page for field ' +
                JSON.stringify(keywords[0] && keywords[0].target_field));
            return;
        }

        // Clear any existing admin keyword highlights
        this.clearKeywordHighlights();

        const createdOverlays = [];

        keywords.forEach((keyword) => {
            const { label, start, end, text, reasoning, schema, color } = keyword;

            // Resolve the container and strategy for the field these offsets
            // index. This used to be `#span-overlays` and
            // `this.positioningStrategy` unconditionally -- neither of which
            // exists on an `instance_display` page, where overlays live in
            // `span-overlays-<field>` and each field has its own strategy. The
            // function returned at the first `if (!spanOverlays)` with no log,
            // so the whole feature ended one step before the reader: the file
            // loaded, the API answered with correct offsets, and the annotator
            // saw plain text.
            const where = this.overlayTargetFor(keyword.target_field);
            if (!where || !where.strategy || !where.strategy.isInitialized) {
                console.warn('[SpanManager] Nowhere to draw this keyword ' +
                    'highlight:', { start, end, text, field: keyword.target_field });
                return;
            }
            const { strategy, container: spanOverlays } = where;

            // Use getPositionsFromOffsets() which respects the provided offsets
            const positions = strategy.getPositionsFromOffsets(start, end);
            if (!positions || positions.length === 0) {
                console.warn('[SpanManager] No positions found for admin keyword:', { start, end, text });
                return;
            }

            const span = {
                id: `keyword_${start}_${end}_${Date.now()}`,
                start: start,
                end: end,
                text: text,
                label: label || 'keyword'
            };

            const keywordColor = color || 'rgba(245, 158, 11, 0.8)';
            const overlay = strategy.createOverlay(span, positions, {
                isAiSpan: true,  // Use bordered style
                color: keywordColor
            });

            if (overlay) {
                overlay.dataset.keywordHighlight = 'true';
                overlay.dataset.schema = schema || '';
                overlay.dataset.label = label || '';
                overlay.title = reasoning || `Keyword: "${text}" → ${label}`;
                overlay.classList.add('keyword-highlight-overlay');
                // Admin keywords use a lower z-index than AI keywords
                overlay.style.zIndex = OVERLAY_Z_INDEX.ADMIN_KEYWORD;
                spanOverlays.appendChild(overlay);
                createdOverlays.push(overlay);
            }
        });

        this.keywordHighlights = createdOverlays;
    }

    /**
     * Clear all admin keyword highlight overlays.
     */
    clearKeywordHighlights() {
        // Every container, not just `#span-overlays`: a multi-field page has
        // one per field, and leaving those behind stacked a fresh set of
        // highlights on top of the previous item's on every navigation.
        document.querySelectorAll('.keyword-highlight-overlay')
            .forEach(overlay => overlay.remove());

        this.keywordHighlights = [];
    }

    /**
     * Where to draw an overlay for offsets measured against `targetField`.
     *
     * Returns `{strategy, container}` or null when the page has neither.
     * Multi-field pages (`instance_display`) put overlays in
     * `span-overlays-<field>` and give each field its own strategy; a legacy
     * page has one `#span-overlays` and one `positioningStrategy`.
     */
    overlayTargetFor(targetField) {
        const field = targetField || '';
        const fields = this.fieldStrategies || {};

        if (field && fields[field]) {
            const container = document.getElementById(`span-overlays-${field}`);
            if (container) return { strategy: fields[field], container };
        }

        const legacy = document.getElementById('span-overlays');
        if (this.positioningStrategy && legacy) {
            return { strategy: this.positioningStrategy, container: legacy };
        }

        // Named field is absent or unknown: fall back to the first field that
        // has both halves, so a keyword whose target_field the page does not
        // carry still lands somewhere visible rather than nowhere.
        for (const key of Object.keys(fields)) {
            const container = document.getElementById(`span-overlays-${key}`);
            if (container) return { strategy: fields[key], container };
        }
        if (legacy && this.positioningStrategy) {
            return { strategy: this.positioningStrategy, container: legacy };
        }
        return null;
    }

    // ==================== RESIZE HANDLING ====================

    /**
     * Setup resize handler to reposition overlays when window resizes.
     * Uses debouncing to avoid performance issues during resize.
     */
    setupResizeHandler() {
        let resizeTimeout = null;
        const DEBOUNCE_MS = 150;

        const handleResize = () => {
            if (resizeTimeout) {
                clearTimeout(resizeTimeout);
            }
            resizeTimeout = setTimeout(() => {
                this.repositionAllOverlays();
            }, DEBOUNCE_MS);
        };

        window.addEventListener('resize', handleResize);

        // Also observe container size changes (for dynamic layouts)
        if (typeof ResizeObserver !== 'undefined') {
            const instanceText = document.getElementById('instance-text');
            if (instanceText) {
                const resizeObserver = new ResizeObserver(handleResize);
                resizeObserver.observe(instanceText);
            }
        }

        spanCoreDebugLog('[SpanManager] Resize handler initialized');
    }

    /**
     * Reposition all overlays based on current text positions.
     * Called after resize to ensure overlays stay aligned with text.
     */
    repositionAllOverlays() {
        spanCoreDebugLog('[SpanManager] Repositioning all overlays');

        // Re-render user span overlays
        this.renderSpans();

        // Re-render admin keyword highlights
        if (this.currentInstanceId) {
            this.loadKeywordHighlights(this.currentInstanceId);
        }

        // Clear AI keyword overlays on resize since they're temporary
        // User can re-click the keyword button to regenerate
        this.clearAiSpans();
    }

    // ==================== UNIFIED OVERLAY INTERACTIONS ====================

    /**
     * Setup unified interaction handlers for all overlay types.
     * Provides consistent hover effects and click behavior.
     */
    setupOverlayInteractions() {
        const spanOverlays = document.getElementById('span-overlays');
        if (!spanOverlays) return;

        // Use event delegation for hover effects
        spanOverlays.addEventListener('mouseenter', (e) => {
            const segment = e.target.closest('.span-highlight-segment, .span-segment');
            if (segment) {
                this.handleSegmentHover(segment, true);
            }
        }, true);

        spanOverlays.addEventListener('mouseleave', (e) => {
            const segment = e.target.closest('.span-highlight-segment, .span-segment');
            if (segment) {
                this.handleSegmentHover(segment, false);
            }
        }, true);

        spanCoreDebugLog('[SpanManager] Overlay interactions initialized');
    }

    /**
     * Handle hover state for overlay segments.
     * @param {Element} segment - The segment element
     * @param {boolean} isHovering - Whether mouse is entering or leaving
     */
    handleSegmentHover(segment, isHovering) {
        const overlay = segment.closest('.span-overlay, .span-overlay-pure, .span-overlay-ai, .ai-keyword-overlay, .keyword-highlight-overlay');
        if (!overlay) return;

        if (isHovering) {
            // Highlight all segments of the same overlay
            overlay.querySelectorAll('.span-highlight-segment, .span-segment').forEach(seg => {
                seg.style.filter = 'brightness(0.85)';
            });

            // Show tooltip if available (for AI/keyword overlays without controls)
            const tooltipText = overlay.title || overlay.dataset.label;
            const hasControls = overlay.querySelector('.span-controls');
            if (tooltipText && !hasControls) {
                this.showOverlayTooltip(segment, tooltipText);
            }
        } else {
            // Remove highlight
            overlay.querySelectorAll('.span-highlight-segment, .span-segment').forEach(seg => {
                seg.style.filter = '';
            });
            this.hideOverlayTooltip();
        }
    }

    /**
     * Show tooltip near a segment.
     * @param {Element} segment - The segment to position tooltip near
     * @param {string} text - The tooltip text
     */
    showOverlayTooltip(segment, text) {
        const spanOverlays = document.getElementById('span-overlays');
        if (!spanOverlays) return;

        let tooltip = document.getElementById('overlay-tooltip');
        if (!tooltip) {
            tooltip = document.createElement('div');
            tooltip.id = 'overlay-tooltip';
            tooltip.className = 'overlay-tooltip';
            tooltip.style.cssText = `
                position: absolute;
                background: rgba(0, 0, 0, 0.85);
                color: white;
                padding: 4px 8px;
                border-radius: 4px;
                font-size: 12px;
                pointer-events: none;
                z-index: ${OVERLAY_Z_INDEX.TOOLTIP};
                white-space: nowrap;
                max-width: 300px;
                overflow: hidden;
                text-overflow: ellipsis;
            `;
            spanOverlays.appendChild(tooltip);
        }

        const rect = segment.getBoundingClientRect();
        const containerRect = document.getElementById('instance-text').getBoundingClientRect();

        tooltip.textContent = text;
        tooltip.style.left = `${rect.left - containerRect.left}px`;
        tooltip.style.top = `${Math.max(0, rect.top - containerRect.top - 28)}px`;
        tooltip.style.display = 'block';
    }

    /**
     * Hide the overlay tooltip.
     */
    hideOverlayTooltip() {
        const tooltip = document.getElementById('overlay-tooltip');
        if (tooltip) {
            tooltip.style.display = 'none';
        }
    }
}

// Initialize global span manager
window.spanManager = new SpanManager();

/**
 * Initialize the span manager.
 * Called once when DOM is ready, with a single retry fallback.
 */
function initializeSpanManager() {
    if (window.spanManager && !window.spanManager.isInitialized) {
        window.spanManager.initialize().catch((error) => {
            console.error('[SpanManager] Initialization failed:', error);
        });
    }
}

// Initialize when DOM is ready
if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initializeSpanManager);
} else {
    // DOM already loaded, initialize immediately
    initializeSpanManager();
}

// Single retry fallback after 1 second
// Handles edge cases where text-content isn't populated yet on initial load
// (e.g., content loaded via AJAX after DOMContentLoaded)
setTimeout(() => {
    if (window.spanManager && !window.spanManager.isInitialized) {
        console.debug('[SpanManager] Retry initialization after 1s timeout');
        initializeSpanManager();
    }
}, 1000);

// Export for testing
if (typeof module !== 'undefined' && module.exports) {
    module.exports = {
        SpanManager, UnifiedPositioningStrategy, getFontMetrics,
        spanFillColour, spanEdgeColour, SPAN_FILL_ALPHA, mergeLineRects,
    };
}
