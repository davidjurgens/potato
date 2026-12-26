/**
 * Adjudication Module - Main Controller
 *
 * Manages the adjudication workflow: queue navigation, item loading,
 * decision submission, and timing tracking.
 */

(function () {
    'use strict';

    var config = window.ADJ_CONFIG || {};
    var schemes = window.ANNOTATION_SCHEMES || [];
    //: Image behind the current item, for the geometry overlay in the
    //: adjudication forms. Empty for non-image items.
    var currentImageUrl = '';
    var queue = [];
    var currentItemId = null;
    var currentQueueIndex = -1;
    // The item whose page is showing or loading. A queue reload that finds
    // it again leaves it alone: reloading it would redraw the decision form
    // and drop the adjudicator's unsaved choices.
    var shownItemId = null;
    var loadSeq = 0;              // the newest loadItem; an older response is dropped
    var itemStartTime = null;
    var currentFilter = 'pending';
    var navHistory = [];
    var navHistoryPos = -1;

    // DOM references
    var queueList = document.getElementById('adj-queue-list');
    var itemView = document.getElementById('adj-item-view');
    var emptyState = document.getElementById('adj-empty-state');
    var navBar = document.getElementById('adj-nav-bar');

    /**
     * Initialize the adjudication interface
     */
    function init() {
        // Deep link: /adjudicate?instance=<id> pre-selects that item
        // (used by the judge-alignment dashboard's open-in-adjudication links)
        try {
            var wanted = new URLSearchParams(window.location.search).get('instance');
            if (wanted) currentItemId = wanted;
        } catch (e) { /* older browsers: ignore */ }
        loadQueue(currentFilter === 'all' ? null : currentFilter);
        bindNavigation();
        bindFilters();
        bindQueueKeys();
        bindDrawer();
        bindResponsesToggle();
    }

    /**
     * Phone layout: the queue is a drawer. It starts open (it is the first
     * screen), and folds into its toggle bar once an item is chosen.
     */
    function setDrawerOpen(open) {
        var sidebar = document.getElementById('adj-sidebar');
        var toggle = document.getElementById('adj-drawer-toggle');
        if (!sidebar || !toggle) return;
        sidebar.classList.toggle('adj-drawer-closed', !open);
        toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    }

    function bindDrawer() {
        var toggle = document.getElementById('adj-drawer-toggle');
        if (!toggle) return;
        toggle.addEventListener('click', function () {
            setDrawerOpen(toggle.getAttribute('aria-expanded') !== 'true');
        });
    }

    function updateDrawerCount() {
        var el = document.getElementById('adj-drawer-count');
        if (el) el.textContent = '(' + queue.length + ')';
    }

    /** Remember whether the adjudicator folded the annotator overview away. */
    function bindResponsesToggle() {
        var section = document.getElementById('adj-responses-section');
        if (!section) return;
        try {
            if (window.localStorage.getItem('potato.adj.responsesOpen') === '0') {
                section.open = false;
            }
        } catch (e) { /* storage unavailable: keep it open */ }
        section.addEventListener('toggle', function () {
            try {
                window.localStorage.setItem('potato.adj.responsesOpen', section.open ? '1' : '0');
            } catch (e) { /* ignore */ }
        });
    }

    /**
     * Load the adjudication queue from API
     */
    function loadQueue(statusFilter, refresh) {
        var params = [];
        if (statusFilter && statusFilter !== 'all') {
            params.push('status=' + encodeURIComponent(statusFilter));
        }
        // Rescan every item now rather than when the queue next goes stale.
        if (refresh) params.push('refresh=1');
        var url = '/adjudicate/api/queue' + (params.length ? '?' + params.join('&') : '');

        return fetch(url)
            .then(function (r) { return r.json(); })
            .then(function (data) {
                queue = data.items || [];
                renderQueue();
                updateProgress();

                // If we had a current item, re-select it (skip history since it's a refresh)
                if (currentItemId) {
                    var found = queue.findIndex(function (i) { return i.instance_id === currentItemId; });
                    if (found >= 0 && currentItemId === shownItemId) {
                        currentQueueIndex = found;
                        markActive(found);
                    } else if (found >= 0) {
                        selectQueueItem(found, true);
                    }
                } else if (queue.length > 0 && !isNarrow()) {
                    // Open the first item rather than greeting the adjudicator
                    // with "select an item": on a wide screen the queue stays
                    // in view beside it, so nothing is hidden by doing so. On
                    // a phone the queue IS the first screen, so leave it.
                    var first = queue.findIndex(function (i) { return i.status === 'pending'; });
                    selectQueueItem(first >= 0 ? first : 0);
                } else if (queue.length === 0) {
                    showQueueEmptyState();
                }
            })
            .catch(function (err) {
                console.error('Failed to load adjudication queue:', err);
                showMessage(emptyState, 'error',
                    'The adjudication queue could not be loaded',
                    'The request to /adjudicate/api/queue failed (' + err.message +
                    '). Check that the server is still running, then reload.');
            });
    }

    /** Phone-width layout, where the queue is a drawer above the item. */
    function isNarrow() {
        return window.matchMedia && window.matchMedia('(max-width: 767px)').matches;
    }

    /**
     * Replace the empty-state panel's content. `kind` picks the icon:
     * 'done' | 'empty' | 'error'.
     */
    function showMessage(panel, kind, heading, body) {
        if (!panel) return;
        var icon = kind === 'done' ? 'fa-circle-check' :
            (kind === 'error' ? 'fa-triangle-exclamation' : 'fa-inbox');
        panel.className = 'adj-empty-state adj-empty-' + kind;
        panel.innerHTML = '<i class="fas ' + icon + '" aria-hidden="true"></i>' +
            '<h5>' + AdjudicationForms.escapeHtml(heading) + '</h5>' +
            '<p>' + AdjudicationForms.escapeHtml(body) + '</p>';
        panel.style.display = 'flex';
        if (itemView) itemView.style.display = 'none';
        if (navBar) navBar.style.display = 'none';
    }

    /** What an empty queue means depends on the filter that emptied it. */
    function showQueueEmptyState() {
        if (currentFilter === 'pending') {
            showMessage(emptyState, 'done', 'Nothing left to adjudicate',
                'Every item in the queue has a decision or was skipped. ' +
                'Use "All" or "Done" to review earlier decisions.');
        } else if (currentFilter === 'completed') {
            showMessage(emptyState, 'empty', 'No decisions yet',
                'Items appear here once you submit a decision for them.');
        } else {
            showMessage(emptyState, 'empty', 'The queue is empty',
                'No item has enough annotations to need adjudication yet. ' +
                'An item enters the queue once min_annotations annotators have labelled it ' +
                'and their agreement is below agreement_threshold.');
        }
    }

    /**
     * Render the queue sidebar.
     *
     * Each entry is a <button>, so the queue is reachable by keyboard; it was a
     * <div> with a click handler, and Tab went from the filters straight into
     * the decision form. Only one entry is in the tab order (roving tabindex):
     * a queue of 500 items should be one Tab stop, walked with the arrow keys.
     */
    function renderQueue() {
        if (!queueList) return;
        queueList.innerHTML = '';
        updateDrawerCount();

        if (queue.length === 0) {
            var none = document.createElement('p');
            none.className = 'adj-queue-empty';
            none.textContent = currentFilter === 'pending' ? 'No pending items' :
                (currentFilter === 'completed' ? 'No completed items' : 'No items in queue');
            queueList.appendChild(none);
            return;
        }

        var activeIndex = queue.findIndex(function (i) { return i.instance_id === currentItemId; });

        queue.forEach(function (item, index) {
            var el = document.createElement('button');
            el.type = 'button';
            el.className = 'adj-queue-item';
            if (item.status === 'completed') el.className += ' completed';
            if (item.status === 'skipped') el.className += ' skipped';
            if (index === activeIndex) {
                el.className += ' active';
                el.setAttribute('aria-current', 'true');
            }
            el.dataset.instanceId = item.instance_id;
            el.tabIndex = index === (activeIndex >= 0 ? activeIndex : 0) ? 0 : -1;

            var status = item.status === 'completed' ? '<span class="adj-queue-status">Done</span>' :
                (item.status === 'skipped' ? '<span class="adj-queue-status">Skipped</span>' : '');
            var preview = item.text_preview ?
                '<div class="adj-queue-item-preview">' +
                AdjudicationForms.escapeHtml(item.text_preview) + '</div>' : '';

            el.innerHTML = '<div class="adj-queue-item-id">' +
                AdjudicationForms.escapeHtml(item.instance_id) + status + '</div>' +
                preview +
                '<div class="adj-queue-item-meta">' +
                '<span>' + item.num_annotators + ' annotators</span>' +
                getAgreementBadge(item.overall_agreement) + auditBadge(item) +
                '</div>';

            el.addEventListener('click', function () {
                selectQueueItem(index);
            });

            queueList.appendChild(el);
        });
    }

    /** Arrow keys move through the queue; Enter/Space are the button's own. */
    function bindQueueKeys() {
        if (!queueList) return;
        queueList.addEventListener('keydown', function (e) {
            var items = Array.prototype.slice.call(queueList.querySelectorAll('.adj-queue-item'));
            var at = items.indexOf(document.activeElement);
            if (at < 0) return;
            var to = null;
            if (e.key === 'ArrowDown') to = Math.min(at + 1, items.length - 1);
            else if (e.key === 'ArrowUp') to = Math.max(at - 1, 0);
            else if (e.key === 'Home') to = 0;
            else if (e.key === 'End') to = items.length - 1;
            if (to === null) return;
            e.preventDefault();
            // Stop the page-level ArrowLeft/Right handler from also firing.
            e.stopPropagation();
            items[at].tabIndex = -1;
            items[to].tabIndex = 0;
            items[to].focus();
        });
    }

    /**
     * Get agreement badge HTML
     */
    function getAgreementBadge(agreement) {
        if (agreement === null || agreement === undefined) {
            return '<span class="adj-agreement-badge adj-agreement-none" ' +
                'title="No schema on this item can be scored for agreement">' +
                'no score</span>';
        }
        var pct = Math.round(agreement * 100);
        var cls = 'adj-agreement-low';
        var word = 'low';
        if (agreement >= 0.75) { cls = 'adj-agreement-high'; word = 'high'; }
        else if (agreement >= 0.5) { cls = 'adj-agreement-medium'; word = 'medium'; }

        return '<span class="adj-agreement-badge ' + cls + '" ' +
            'title="Annotator agreement ' + pct + '% (' + word + ')">' + pct + '% agree</span>';
    }

    /**
     * Update progress display
     */
    function updateProgress() {
        fetch('/adjudicate/api/stats')
            .then(function (r) { return r.json(); })
            .then(function (stats) {
                var fill = document.getElementById('adj-progress-fill');
                var text = document.getElementById('adj-progress-text');
                if (fill) {
                    fill.style.width = Math.round(stats.completion_rate * 100) + '%';
                }
                if (text) {
                    text.textContent = stats.completed + '/' + stats.total +
                        ' completed (' + Math.round(stats.completion_rate * 100) + '%)';
                }
            });
    }

    /**
     * Push an item to navigation history (browser-style back/forward)
     */
    function pushToHistory(instanceId) {
        // Truncate any forward history
        if (navHistoryPos < navHistory.length - 1) {
            navHistory = navHistory.slice(0, navHistoryPos + 1);
        }
        // Don't push consecutive duplicates
        if (navHistory.length === 0 || navHistory[navHistory.length - 1] !== instanceId) {
            navHistory.push(instanceId);
        }
        navHistoryPos = navHistory.length - 1;
    }

    /**
     * Mark queue entry `index` as the open item (-1: none). Keeps the roving
     * tabindex on the open entry, so Tab into the queue lands on it.
     */
    function markActive(index) {
        if (!queueList) return;
        var items = queueList.querySelectorAll('.adj-queue-item');
        items.forEach(function (el, i) {
            var on = i === index;
            el.classList.toggle('active', on);
            if (on) el.setAttribute('aria-current', 'true');
            else el.removeAttribute('aria-current');
            el.tabIndex = (on || (index < 0 && i === 0)) ? 0 : -1;
        });
    }

    /**
     * Select and load a queue item
     * @param {number} index - Index in the current queue array
     * @param {boolean} skipHistory - If true, don't push to navigation history
     */
    function selectQueueItem(index, skipHistory) {
        if (index < 0 || index >= queue.length) return;

        var item = queue[index];
        if (!skipHistory && item.instance_id === currentItemId && index === currentQueueIndex) {
            // The item already open (or opening): reloading it would redraw
            // the decision form and drop the adjudicator's unsaved edits.
            markActive(index);
            if (isNarrow()) setDrawerOpen(false);
            return;
        }
        currentQueueIndex = index;
        currentItemId = item.instance_id;

        if (!skipHistory) {
            pushToHistory(currentItemId);
        }

        markActive(index);
        // On a phone, opening an item is the end of using the queue.
        if (isNarrow()) setDrawerOpen(false);
        shownItemId = item.instance_id;
        loadItem(item.instance_id);
    }

    /**
     * Load full item data from API
     */
    function loadItem(instanceId) {
        var seq = ++loadSeq;
        fetch('/adjudicate/api/item/' + encodeURIComponent(instanceId))
            .then(function (r) { return r.json(); })
            .then(function (data) {
                // A newer load started meanwhile: rendering this one would
                // show the item the adjudicator moved away from.
                if (seq !== loadSeq) return;
                if (data.error) {
                    console.error('Error loading item:', data.error);
                    currentItemId = null;     // so clicking it again retries
                    shownItemId = null;
                    return;
                }
                renderItem(data);

                // Phase 3: render similar items and annotator signals
                if (data.similar_items && data.similar_items.length > 0) {
                    renderSimilarItems(data.similar_items);
                } else {
                    var simPanel = document.getElementById('adj-similar-items-panel');
                    if (simPanel) simPanel.style.display = 'none';
                }
                if (data.annotator_signals) {
                    renderAnnotatorSignals(data.annotator_signals);
                }
                renderAnnotatorOrigins(data.item && data.item.annotator_origins);
                loadExplainer(instanceId, data.item, seq);

                itemStartTime = Date.now();
            })
            .catch(function (err) {
                console.error('Failed to load item:', err);
                if (seq === loadSeq) { currentItemId = null; shownItemId = null; }   // so clicking it again retries
            });
    }

    /**
     * Render a loaded item
     */
    function renderItem(data) {
        var item = data.item;
        var itemText = data.item_text || '';
        var itemData = data.item_data || {};

        // The image behind any geometry annotation. For image projects the
        // instance text IS the image URL (item_properties.text_key points at
        // the image field), with the raw item as a fallback for projects that
        // display something else as text.
        currentImageUrl = findImageUrl(itemText, itemData);
        var decision = data.decision;

        // Show item view, hide empty state
        if (emptyState) emptyState.style.display = 'none';
        if (itemView) itemView.style.display = 'block';
        if (navBar) navBar.style.display = 'flex';

        // Item header
        var idEl = document.getElementById('adj-item-id');
        if (idEl) idEl.textContent = 'Item: ' + item.instance_id;

        var agEl = document.getElementById('adj-item-agreement');
        if (agEl) {
            agEl.innerHTML = getAgreementBadge(item.overall_agreement) + auditBadge(item);
        }

        var annEl = document.getElementById('adj-item-annotators');
        if (annEl) annEl.textContent = item.num_annotators + ' annotators';

        // Check if any schema is a span type
        var hasSpans = schemes.some(function(s) {
            return s.annotation_type === 'span';
        });

        // Item text - render with span overlay container if needed
        var textEl = document.getElementById('adj-item-text');
        if (textEl) {
            if (hasSpans && itemText) {
                // Render text with a span overlay container for dashed overlays
                textEl.innerHTML = '<div class="adj-span-text-container" id="adj-span-text-container">' +
                    '<div class="adj-span-overlays" id="adj-span-overlays"></div>' +
                    '<div class="adj-span-text-content" id="adj-span-text-content">' +
                    AdjudicationForms.escapeHtml(itemText) + '</div></div>';
            } else if (data.item_display_html) {
                // The project's own instance_display, rendered server-side --
                // the same markup the annotators were looking at. Injected as
                // HTML for the same reason the annotation page does: it is
                // generated from the project's config, not from user input, and
                // escaping it here would show the adjudicator a different item
                // than the one being adjudicated, which is the whole defect.
                textEl.innerHTML = data.item_display_html;
            } else if (typeof itemData === 'object' && Object.keys(itemData).length > 0) {
                // No instance_display configured: fall back to the raw fields,
                // minus the ones the server writes for itself. `displayed_text`
                // is a rendered copy of the text field, so printing it showed
                // the adjudicator the same passage twice under an internal name.
                var internal = data.item_internal_fields || [];
                // The id field is skipped too: the header already says
                // "Item: <id>", and printing it again as `id: item_001` put a
                // second copy of it above the text being adjudicated.
                var fields = Object.keys(itemData).filter(function (key) {
                    return internal.indexOf(key) === -1 &&
                        typeof itemData[key] === 'string' &&
                        itemData[key] !== String(item.instance_id);
                });
                var html = '';
                fields.forEach(function (key) {
                    // A lone field needs no caption; it is simply the item.
                    var caption = fields.length > 1 ?
                        '<div class="adj-item-field-name">' +
                        AdjudicationForms.escapeHtml(key) + '</div>' : '';
                    html += '<div class="adj-item-field">' + caption +
                        '<div class="adj-item-field-value">' +
                        AdjudicationForms.escapeHtml(itemData[key]) + '</div></div>';
                });
                textEl.innerHTML = html || AdjudicationForms.escapeHtml(itemText);
            } else {
                textEl.textContent = itemText;
            }
        }

        // Reset form state
        AdjudicationForms.resetColors();
        // Clear adopted spans
        window._adjAdoptedSpans = {};
        // Store span data globally for adopt functions
        window._adjSpanData = item.span_annotations || {};

        // Render annotator responses + decision forms per schema
        renderResponsesAndForms(item);

        // Render span overlays on the text if we have spans
        if (hasSpans && item.span_annotations) {
            renderSpanOverlays(item.span_annotations, itemText);
        }

        // Reset, THEN restore. The reset used to run second, so reopening a
        // decided item showed its labels but wiped the confidence, notes and
        // error types that had been saved with them.
        resetMetadata();
        if (decision) {
            populateExistingDecision(decision);
        }

        // Bind form interactions
        AdjudicationForms.bindFormEvents();
    }

    /**
     * Render dashed span overlays for all annotators on the text
     */
    function renderSpanOverlays(spanAnnotations, text) {
        var container = document.getElementById('adj-span-text-content');
        var overlayContainer = document.getElementById('adj-span-overlays');
        if (!container || !overlayContainer || !text) return;

        // Wait a frame for layout to settle
        requestAnimationFrame(function() {
            var containerRect = container.getBoundingClientRect();
            overlayContainer.innerHTML = '';

            Object.keys(spanAnnotations).forEach(function(userId) {
                var spans = spanAnnotations[userId];
                if (!spans || spans.length === 0) return;

                // The same identity class the chips in the span form use, so
                // an outline and the chip naming its annotator match.
                var whoClass = AdjudicationForms.getAnnotatorColor(userId);

                spans.forEach(function(span) {
                    var start = span.start;
                    var end = span.end;
                    if (start === undefined || end === undefined) return;

                    // Calculate positions using Range API
                    var positions = getTextPositions(container, start, end);
                    if (!positions || positions.length === 0) return;

                    positions.forEach(function(pos) {
                        var overlay = document.createElement('div');
                        overlay.className = 'adj-span-overlay ' + whoClass;
                        overlay.style.left = pos.left + 'px';
                        overlay.style.top = pos.top + 'px';
                        overlay.style.width = pos.width + 'px';
                        overlay.style.height = pos.height + 'px';
                        overlay.title = (span.name || 'span') + ' (' + userId + ')';

                        // Add a label on the first segment
                        if (pos === positions[0]) {
                            var label = document.createElement('span');
                            label.className = 'adj-span-overlay-label';
                            label.textContent = (span.name || 'span') + ' (' + userId + ')';
                            overlay.appendChild(label);
                        }

                        overlayContainer.appendChild(overlay);
                    });
                });
            });
        });
    }

    /**
     * Get pixel positions for a text range using the Range API
     */
    function getTextPositions(container, startOffset, endOffset) {
        var textNode = null;
        var walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT, null, false);
        var currentOffset = 0;
        var positions = [];

        // Find the text nodes and create a range
        var range = document.createRange();
        var rangeStartSet = false;
        var rangeEndSet = false;

        while (walker.nextNode()) {
            var node = walker.currentNode;
            var nodeLen = node.textContent.length;
            var nodeStart = currentOffset;
            var nodeEnd = currentOffset + nodeLen;

            if (!rangeStartSet && startOffset >= nodeStart && startOffset <= nodeEnd) {
                range.setStart(node, startOffset - nodeStart);
                rangeStartSet = true;
            }

            if (!rangeEndSet && endOffset >= nodeStart && endOffset <= nodeEnd) {
                range.setEnd(node, endOffset - nodeStart);
                rangeEndSet = true;
                break;
            }

            currentOffset = nodeEnd;
        }

        if (!rangeStartSet || !rangeEndSet) return positions;

        var containerRect = container.getBoundingClientRect();
        var rects = range.getClientRects();

        for (var i = 0; i < rects.length; i++) {
            positions.push({
                left: rects[i].left - containerRect.left,
                top: rects[i].top - containerRect.top,
                width: rects[i].width,
                height: rects[i].height
            });
        }

        return positions;
    }

    /**
     * Render annotator response cards and decision forms for each schema
     */
    /** Best guess at the item's image URL, or '' if it has none. */
    function findImageUrl(itemText, itemData) {
        var looksLikeImage = function (v) {
            return typeof v === 'string' &&
                /^(https?:\/\/|\/)[^\s]+\.(jpe?g|png|gif|webp|bmp|svg|tiff?)(\?|$)/i.test(v);
        };
        if (looksLikeImage(itemText)) return itemText;
        var keys = ['image_url', 'image', 'img_url', 'url', 'file_name', 'image_path'];
        for (var i = 0; i < keys.length; i++) {
            if (looksLikeImage(itemData[keys[i]])) return itemData[keys[i]];
        }
        return '';
    }

    function renderResponsesAndForms(item) {
        var responsesContainer = document.getElementById('adj-responses-container');
        var decisionsContainer = document.getElementById('adj-decision-forms');

        if (!responsesContainer || !decisionsContainer) return;

        responsesContainer.innerHTML = '';
        decisionsContainer.innerHTML = '';

        var shown = schemes.filter(function (schema) {
            // Display-only types have nothing to adjudicate.
            var t = schema.annotation_type || '';
            return t !== 'pure_display' && t !== 'video';
        });

        renderAnnotatorSummary(item, shown, responsesContainer);

        shown.forEach(function (schema) {
            var schemaName = schema.name || '';
            var schemaType = schema.annotation_type || '';

            var agreement = item.agreement_scores[schemaName];
            var agreementHtml = '';
            if (agreement !== undefined && config.show_agreement_scores) {
                agreementHtml = getAgreementBadge(agreement);
            }

            // The decision form is where each answer is shown against the
            // option it chose (the chips beside every label), so the
            // per-schema agreement belongs on its header.
            var formHtml = '<div class="adj-decision-schema">';
            formHtml += '<div class="adj-decision-schema-name">' +
                '<span>' + AdjudicationForms.escapeHtml(schemaName) +
                ' <span class="adj-schema-type">' + AdjudicationForms.escapeHtml(schemaType) + '</span></span>' +
                agreementHtml + '</div>';
            formHtml += AdjudicationForms.renderForm(schema, item.annotations, item.behavioral_data, config, item.span_annotations, currentImageUrl);
            formHtml += nothingHereControl(item, schemaName);
            formHtml += '</div>';

            decisionsContainer.innerHTML += formHtml;
        });
        // Volume decisions start their viewers once the markup is on the page.
        if (typeof window.VolumeAnnotationManager === 'function') {
            AdjudicationForms.mountVolumeForms(item.instance_id, item.annotations);
        }
    }

    /**
     * One row per annotator: what they answered on every schema, how long
     * they took, and (filled in later) their signal flags.
     *
     * This replaced a card per annotator PER SCHEMA, which repeated each
     * annotator's flags once for every schema and restated, above the
     * decision form, the answers the form's own chips already show -- about
     * 600px of scrolling before the adjudicator could decide anything.
     */
    var NOTHING_HERE_TEXT = 'Nothing to mark here';

    /** Whether this annotator answered "Nothing to mark here" on a schema. */
    function saidNothing(item, userId, schemaName) {
        var ticked = (item.nothing_here || {})[userId] || [];
        return ticked.indexOf(schemaName) !== -1;
    }

    /**
     * Under a schema's decision form: the annotators who answered "Nothing to
     * mark here", and, where the schema offers it, the choice to rule that
     * way. That answer has no shapes or spans to pick, so without the choice
     * an item every annotator ticked could not be decided at all.
     */
    function nothingHereControl(item, schemaName) {
        var esc = AdjudicationForms.escapeHtml;
        var offered = (config.nothing_options || []).indexOf(schemaName) !== -1;
        var who = Object.keys(item.nothing_here || {}).filter(function (u) {
            return saidNothing(item, u, schemaName);
        });
        if (!offered && !who.length) return '';
        var html = '<div class="adj-nothing-here" data-schema="' + esc(schemaName) + '">';
        if (offered) {
            html += '<label class="adj-nothing-here-choice">' +
                '<input type="checkbox" class="adj-nothing-here-cb" data-schema="' +
                esc(schemaName) + '"> ' + NOTHING_HERE_TEXT + '</label>';
        }
        if (who.length) {
            html += '<span class="adj-nothing-here-who">' +
                (offered ? 'Answered by ' : NOTHING_HERE_TEXT + ': ') +
                who.map(function (u) {
                    return '<span data-annotator="' + esc(u) + '">' + esc(u) + '</span>';
                }).join(', ') + '</span>';
        }
        return html + '</div>';
    }

    function renderAnnotatorSummary(item, shown, container) {
        var annotators = [];
        Object.keys(item.annotations || {}).concat(Object.keys(item.span_annotations || {}))
            .concat(Object.keys(item.nothing_here || {}))
            .forEach(function (u) { if (annotators.indexOf(u) === -1) annotators.push(u); });

        var count = document.getElementById('adj-responses-count');
        if (count) count.textContent = annotators.length;

        var html = '';
        annotators.forEach(function (userId) {
            var userAnn = (item.annotations || {})[userId] || {};
            var answers = '';
            shown.forEach(function (schema) {
                var name = schema.name || '';
                var type = schema.annotation_type || '';
                var text = null;
                if (type === 'span') {
                    var spans = ((item.span_annotations || {})[userId] || []).filter(function (sp) {
                        return sp.schema === name || !sp.schema;
                    });
                    if (spans.length) text = spans.length + (spans.length === 1 ? ' span' : ' spans');
                } else if (type === 'volume_annotation') {
                    if (userAnn[name] !== undefined) text = formatVolumeSummary(userAnn[name]);
                } else if (type === 'image_annotation' || type === 'audio_annotation' || type === 'video_annotation') {
                    if (userAnn[name] !== undefined) text = formatComplexAnnotationSummary(userAnn[name], type);
                } else if (userAnn[name] !== undefined) {
                    text = formatAnnotationValue(userAnn[name]);
                }
                // Marks stored beside a "Nothing to mark here" tick are the
                // answer, so the tick shows only where there are none.
                if ((text === null || text === '') && saidNothing(item, userId, name)) {
                    text = NOTHING_HERE_TEXT;
                }
                if (text === null || text === '') return;
                answers += '<span class="adj-answer">' +
                    (shown.length > 1 ? '<span class="adj-answer-schema">' +
                        AdjudicationForms.escapeHtml(name) + '</span> ' : '') +
                    AdjudicationForms.escapeHtml(text) + '</span>';
            });

            var bd = (item.behavioral_data || {})[userId];
            var ms = bd ? (bd.total_time_ms || 0) : 0;
            var timing = AdjudicationForms.formatTime(ms);
            var isFast = config.fast_decision_warning_ms > 0 && ms > 0 &&
                ms < config.fast_decision_warning_ms;

            // Why the rater answered as it did, where it said: a model's
            // reasoning or an imported rationale column. Collapsed, because
            // a model's reasoning can run to paragraphs.
            var notes = (item.rationales || {})[userId] || {};
            var noteKeys = Object.keys(notes).filter(function (k) { return notes[k]; });
            var reasoning = '';
            if (noteKeys.length) {
                reasoning = '<details class="adj-annotator-rationale"><summary>Reasoning</summary>' +
                    noteKeys.map(function (k) {
                        return '<p>' + (noteKeys.length > 1 || shown.length > 1 ?
                            '<span class="adj-answer-schema">' + AdjudicationForms.escapeHtml(k) +
                            '</span> ' : '') + AdjudicationForms.escapeHtml(notes[k]) + '</p>';
                    }).join('') + '</details>';
            }

            html += '<div class="adj-annotator-card" role="listitem" data-annotator="' +
                AdjudicationForms.escapeHtml(userId) + '">';
            html += '<div class="adj-annotator-name">' + AdjudicationForms.escapeHtml(userId) + '</div>';
            html += '<div class="adj-annotator-value">' + (answers ||
                '<span class="adj-answer adj-answer-none">no answer</span>') + '</div>';
            if (config.show_timing_data && timing) {
                html += '<div class="adj-annotator-timing' + (isFast ? ' adj-timing-warning' : '') + '"' +
                    (isFast ? ' title="Faster than fast_decision_warning_ms (' +
                        config.fast_decision_warning_ms + ' ms)"' : '') + '>' +
                    '<i class="fas ' + (isFast ? 'fa-triangle-exclamation' : 'fa-clock') +
                    '" aria-hidden="true"></i> ' + timing +
                    (isFast ? '<span class="visually-hidden"> (fast)</span>' : '') + '</div>';
            }
            html += reasoning;
            html += '</div>';
        });
        container.innerHTML = html;
    }

    /**
     * An item its annotators agreed on, queued as part of the audit sample
     * (adjudication.audit_unanimous_rate). Said on the item so the
     * adjudicator knows the answers shown are an agreement being checked.
     */
    function auditBadge(item) {
        if (!item || !item.audit) return '';
        return '<span class="adj-badge adj-badge-audit" title="The annotators agreed on ' +
            'this item. It is in the audit sample, which checks how often agreement is ' +
            'wrong.">Audit</span>';
    }

    /**
     * A volume answer in a line: each label's voxels and slices
     * ("Lesion: 800 voxels on 8 slices"), not the stored run-length JSON.
     */
    function formatVolumeSummary(val) {
        var data = val;
        if (data && typeof data === 'object' && data._data !== undefined) data = data._data;
        try { if (typeof data === 'string') data = JSON.parse(data); } catch (e) { return 'annotated'; }
        var masks = (data && data.masks) || {};
        var parts = Object.keys(masks).map(function (label) {
            var voxels = 0, slices = 0;
            Object.keys(masks[label] || {}).forEach(function (k) {
                var runs = masks[label][k] || [], n = 0;
                for (var i = 1; i < runs.length; i += 2) n += runs[i];
                if (n) { voxels += n; slices += 1; }
            });
            return voxels ? label + ': ' + voxels + ' voxels on ' + slices + ' slice' +
                (slices === 1 ? '' : 's') : null;
        }).filter(Boolean);
        var shapes = (data && data.shapes || []).length;
        if (shapes) parts.push(shapes + ' shape' + (shapes === 1 ? '' : 's'));
        return parts.length ? parts.join('; ') : 'nothing painted';
    }

    /**
     * Format a summary of complex annotation data
     */
    function formatComplexAnnotationSummary(val, schemaType) {
        try {
            var data = typeof val === 'string' ? JSON.parse(val) : val;
            if (schemaType === 'image_annotation') {
                if (Array.isArray(data)) return data.length + ' annotation(s)';
                return '1 annotation';
            }
            if (schemaType === 'audio_annotation' || schemaType === 'video_annotation') {
                if (data.segments) return data.segments.length + ' segment(s)';
                return 'annotated';
            }
        } catch(e) { /* ignore */ }
        return 'annotated';
    }

    /**
     * Format an annotation value for display
     */
    // The annotator-response cards and the decision form below them were
    // formatting the same stored value two different ways: the form printed
    // "Intervention: 30, Outcome measure: 20" while the card above it printed
    // the raw storage dict, {"Exclude":"Exclude"} and
    // {"selected_labels":"Modelling,Zero-shot"} included. One formatter now.
    function formatAnnotationValue(val) {
        return AdjudicationForms.formatAnswer(val);
    }

    /**
     * Populate forms with an existing decision
     */
    function populateExistingDecision(decision) {
        (decision.nothing_here || []).forEach(function (schema) {
            document.querySelectorAll('.adj-nothing-here-cb').forEach(function (cb) {
                if (cb.dataset.schema === schema) cb.checked = true;
            });
        });
        var labels = decision.label_decisions || {};
        Object.keys(labels).forEach(function (schema) {
            var val = labels[schema];

            // Try radio
            var radioInput = document.querySelector(
                'input[name="adj-radio-' + schema + '"][value="' + val + '"]'
            );
            if (radioInput) {
                radioInput.checked = true;
                var option = radioInput.closest('.adj-radio-option');
                if (option) option.classList.add('selected');
                return;
            }

            // Try checkbox
            if (typeof val === 'object') {
                Object.keys(val).forEach(function (k) {
                    if (val[k]) {
                        var cb = document.querySelector(
                            'input[name="adj-check-' + schema + '"][value="' + k + '"]'
                        );
                        if (cb) {
                            cb.checked = true;
                            var opt = cb.closest('.adj-checkbox-option');
                            if (opt) opt.classList.add('selected');
                        }
                    }
                });
                return;
            }

            // Try likert/slider
            var slider = document.querySelector('.adj-likert-input[data-schema="' + schema + '"]');
            if (slider) {
                slider.value = val;
                var valDisplay = document.getElementById('adj-likert-val-' + schema);
                if (valDisplay) valDisplay.textContent = val;
                return;
            }

            // Try text
            var textarea = document.querySelector('textarea[data-schema="' + schema + '"]');
            if (textarea) {
                textarea.value = String(val);
            }
        });

        // Populate metadata
        if (decision.confidence) {
            var confEl = document.getElementById('adj-confidence');
            if (confEl) confEl.value = decision.confidence;
        }

        if (decision.notes) {
            var notesEl = document.getElementById('adj-notes');
            if (notesEl) notesEl.value = decision.notes;
        }

        if (decision.error_taxonomy && decision.error_taxonomy.length > 0) {
            decision.error_taxonomy.forEach(function (tag) {
                var tagEl = document.querySelector('.adj-error-tag[data-tag="' + tag + '"]');
                if (tagEl) {
                    tagEl.classList.add('selected');
                    var cb = tagEl.querySelector('input[type="checkbox"]');
                    if (cb) cb.checked = true;
                }
            });
        }
    }

    /**
     * Reset metadata fields
     */
    function resetMetadata() {
        // Empty, not 'medium'. The template ships the select with no
        // preselected value, and this reset put 'medium' back on every item
        // it rendered -- so require_confidence never fired, and every decision
        // went out as a confidence nobody chose.
        var conf = document.getElementById('adj-confidence');
        if (conf) conf.value = '';
        setFieldError(conf, null);
        setStatus('');

        var notes = document.getElementById('adj-notes');
        if (notes) notes.value = '';

        document.querySelectorAll('.adj-error-tag').forEach(function (tag) {
            tag.classList.remove('selected');
            var cb = tag.querySelector('input[type="checkbox"]');
            if (cb) cb.checked = false;
        });

        var gFlag = document.getElementById('adj-guideline-flag');
        if (gFlag) gFlag.checked = false;

        var gNotes = document.getElementById('adj-guideline-notes');
        if (gNotes) gNotes.classList.remove('visible');

        var gText = document.getElementById('adj-guideline-text');
        if (gText) gText.value = '';
    }

    /**
     * Say something in the action bar's status line ('' clears it).
     * Replaces alert(): a modal dialog blocked the page for a message that
     * belongs next to the button that caused it.
     */
    function setStatus(message, kind) {
        var el = document.getElementById('adj-submit-status');
        if (!el) return;
        el.textContent = message || '';
        el.className = 'adj-submit-status' + (message ? ' adj-status-' + (kind || 'error') : '');
    }

    /** Mark a form control invalid with a message under it, or clear it. */
    function setFieldError(control, message) {
        if (!control) return;
        var id = control.id + '-error';
        var msg = document.getElementById(id);
        if (!message) {
            control.removeAttribute('aria-invalid');
            if (msg) msg.remove();
            return;
        }
        control.setAttribute('aria-invalid', 'true');
        control.setAttribute('aria-describedby', id);
        if (!msg) {
            msg = document.createElement('div');
            msg.id = id;
            msg.className = 'adj-field-error';
            control.insertAdjacentElement('afterend', msg);
        }
        msg.textContent = message;
    }

    /**
     * Submit the current adjudication decision
     */
    function submitDecision() {
        if (!currentItemId) return;

        var result = AdjudicationForms.collectDecisions();
        if (Object.keys(result.decisions).length === 0 &&
                (result.spanDecisions || []).length === 0 &&
                (result.nothingHere || []).length === 0) {
            setStatus('Choose a label in "Your decision" before submitting.');
            return;
        }

        var confEl = document.getElementById('adj-confidence');
        var confidence = confEl ? confEl.value : '';
        if (config.require_confidence && confEl && !confidence) {
            setFieldError(confEl, 'Choose how confident you are in this decision. ' +
                'This task requires it (require_confidence).');
            setStatus('Choose a confidence level first.');
            confEl.scrollIntoView({ block: 'center' });
            confEl.focus();
            return;
        }
        setFieldError(confEl, null);

        var timeSpent = itemStartTime ? Date.now() - itemStartTime : 0;

        // Collect error taxonomy
        var errorTags = [];
        document.querySelectorAll('.adj-error-tag input:checked').forEach(function (cb) {
            errorTags.push(cb.value);
        });

        var payload = {
            instance_id: currentItemId,
            label_decisions: result.decisions,
            span_decisions: result.spanDecisions || [],
            nothing_here: result.nothingHere || [],
            source: result.sources,
            // No `|| 'medium'`: an absent confidence has to reach the server
            // absent, or the export cannot tell a default from a choice.
            confidence: confidence || '',
            notes: (document.getElementById('adj-notes') || {}).value || '',
            error_taxonomy: errorTags,
            guideline_update_flag: (document.getElementById('adj-guideline-flag') || {}).checked || false,
            guideline_update_notes: (document.getElementById('adj-guideline-text') || {}).value || '',
            time_spent_ms: timeSpent
        };

        setStatus('Saving…', 'info');
        fetch('/adjudicate/api/submit', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        })
            .then(function (r) {
                return r.json().catch(function () { return {}; }).then(function (data) {
                    if (!r.ok || data.error) {
                        throw new Error(data.error ||
                            ('The server refused the decision (HTTP ' + r.status + ').'));
                    }
                    return data;
                });
            })
            .then(function () {
                setStatus('');
                // Move to next item
                goToNext();
                // Refresh queue
                loadQueue(currentFilter === 'all' ? null : currentFilter);
            })
            .catch(function (err) {
                console.error('Failed to submit decision:', err);
                setStatus('Not saved: ' + err.message);
            });
    }

    /**
     * Skip the current item
     */
    function skipItem() {
        if (!currentItemId) return;

        fetch('/adjudicate/api/skip/' + encodeURIComponent(currentItemId), {
            method: 'POST'
        })
            .then(function (r) { return r.json(); })
            .then(function () {
                goToNext();
                loadQueue(currentFilter === 'all' ? null : currentFilter);
            });
    }

    /**
     * Navigate to next item
     */
    function goToNext() {
        if (currentQueueIndex < queue.length - 1) {
            selectQueueItem(currentQueueIndex + 1);
        } else {
            // Try to fetch next from API
            fetch('/adjudicate/api/next')
                .then(function (r) { return r.json(); })
                .then(function (data) {
                    if (data.item) {
                        loadQueue(currentFilter === 'all' ? null : currentFilter);
                    } else {
                        // No more items
                        showMessage(emptyState, 'done', 'All done',
                            'There are no more items to adjudicate. ' +
                            'Use "All" or "Done" to review your decisions.');
                    }
                });
        }
    }

    /**
     * Navigate to previous item using navigation history
     */
    function goToPrev() {
        if (navHistoryPos > 0) {
            navHistoryPos--;
            var prevId = navHistory[navHistoryPos];
            currentItemId = prevId;

            // Try to highlight in the sidebar queue
            var found = queue.findIndex(function (i) { return i.instance_id === prevId; });
            // -1 when the item is not in the current filtered queue (e.g. a
            // completed item while viewing Pending).
            currentQueueIndex = found;
            markActive(found);

            shownItemId = prevId;
            loadItem(prevId);
        }
    }

    /**
     * Bind navigation button events
     */
    function bindNavigation() {
        var submitBtn = document.getElementById('adj-btn-submit');
        if (submitBtn) {
            submitBtn.addEventListener('click', submitDecision);
        }

        var skipBtn = document.getElementById('adj-btn-skip');
        if (skipBtn) {
            skipBtn.addEventListener('click', skipItem);
        }

        var prevBtn = document.getElementById('adj-btn-prev');
        if (prevBtn) {
            prevBtn.addEventListener('click', goToPrev);
        }

        // Keyboard shortcuts
        document.addEventListener('keydown', function (e) {
            // Ctrl/Cmd+Enter submits from anywhere, including the notes box --
            // that is where the hand is when the decision is finished.
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
                e.preventDefault();
                submitDecision();
                return;
            }
            // Everything else only when not typing in a field
            if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA' || e.target.tagName === 'SELECT' ||
                    e.target.isContentEditable || e.altKey || e.ctrlKey || e.metaKey) {
                return;
            }

            // A right-to-left page reads from the right: the next item is
            // to the left there.
            var rtl = document.documentElement.dir === 'rtl';
            var forward = rtl ? 'ArrowLeft' : 'ArrowRight';
            var back = rtl ? 'ArrowRight' : 'ArrowLeft';
            if (e.key === forward || e.key === 'n') {
                e.preventDefault();
                goToNext();
            } else if (e.key === back || e.key === 'p') {
                e.preventDefault();
                goToPrev();
            }
        });

        // Clearing a confidence error as soon as one is chosen.
        var confEl = document.getElementById('adj-confidence');
        if (confEl) {
            confEl.addEventListener('change', function () {
                if (confEl.value) {
                    setFieldError(confEl, null);
                    setStatus('');
                }
            });
        }
    }

    /**
     * Render similar items panel (Phase 3)
     */
    /**
     * Disagreement explainer (decision_assist.disagreement_explainer): for
     * each scheme the annotators split on, what the decision model makes of
     * the item. The route answers {enabled: false} when the study has it off.
     */
    function disputedSchemes(item) {
        var bySchema = {};
        Object.keys((item && item.annotations) || {}).forEach(function (user) {
            var answers = item.annotations[user] || {};
            Object.keys(answers).forEach(function (schema) {
                var value = answers[schema];
                var picked = typeof value === 'string' ? value
                    : Object.keys(value || {}).filter(function (k) {
                        var v = value[k];
                        return v !== null && v !== false && v !== '' && v !== 'false';
                    }).join('|');
                (bySchema[schema] = bySchema[schema] || {})[picked] = true;
            });
        });
        return Object.keys(bySchema).filter(function (s) { return Object.keys(bySchema[s]).length > 1; });
    }

    function explainerPanel() {
        var panel = document.getElementById('adj-explainer-panel');
        if (panel) return panel;
        var anchor = document.getElementById('adj-similar-items-panel');
        if (!anchor || !anchor.parentNode) return null;
        panel = document.createElement('div');
        panel.id = 'adj-explainer-panel';
        panel.className = 'adj-explainer-panel';
        panel.setAttribute('aria-live', 'polite');
        anchor.parentNode.insertBefore(panel, anchor);
        return panel;
    }

    function loadExplainer(instanceId, item, seq) {
        var panel = explainerPanel();
        if (!panel) return;
        panel.innerHTML = '';
        panel.style.display = 'none';
        disputedSchemes(item).forEach(function (schema) {
            fetch('/adjudicate/api/explain/' + encodeURIComponent(instanceId) +
                  '?scheme=' + encodeURIComponent(schema))
                .then(function (r) { return r.ok ? r.json() : null; })
                .then(function (result) {
                    if (seq !== loadSeq || !result || !result.enabled || result.error || !result.distribution) return;
                    renderExplainer(panel, schema, result);
                })
                .catch(function () { /* the page works without it */ });
        });
    }

    function renderExplainer(panel, schema, result) {
        var esc = AdjudicationForms.escapeHtml;
        var dist = Object.keys(result.distribution).map(function (k) { return [k, result.distribution[k]]; })
            .sort(function (a, b) { return b[1] - a[1]; });
        var html = '<div class="adj-explainer-block"><h5>What the model makes of <code>' + esc(schema) + '</code></h5>';
        if (result.tag_label) {
            html += '<p class="adj-explainer-tag adj-explainer-tag-' + esc(result.tag) + '">' + esc(result.tag_label) +
                (result.tag === 'gap' ? ': the model is confident and people split, so the guidelines may leave this case open.'
                                      : ': the model is unsure too; consider keeping the disagreement as a soft label.') + '</p>';
        }
        html += '<ul class="adj-explainer-dist">' + dist.map(function (d) {
            var pct = Math.round(d[1] * 100);
            return '<li><span class="adj-explainer-label">' + esc(d[0]) + '</span>' +
                '<span class="adj-explainer-bar" style="width:' + pct + '%"></span>' +
                '<span class="adj-explainer-pct">' + pct + '%</span></li>';
        }).join('') + '</ul>';
        if (result.sentences && result.sentences.length) {
            html += '<p class="adj-explainer-sub">Sentences that move the model most when left out:</p><ol class="adj-explainer-sentences">' +
                result.sentences.map(function (r) {
                    return '<li>' + esc(r.sentence) + (r.supports ? ' <span class="adj-explainer-pull">pulls toward ' + esc(r.supports) + '</span>' : '') + '</li>';
                }).join('') + '</ol>';
        }
        if (result.note) html += '<p class="adj-explainer-note">' + esc(result.note) + '</p>';
        html += '</div>';
        panel.insertAdjacentHTML('beforeend', html);
        panel.style.display = 'block';
    }

    function renderSimilarItems(similarItems) {
        var panel = document.getElementById('adj-similar-items-panel');
        if (!panel || !similarItems || similarItems.length === 0) {
            if (panel) panel.style.display = 'none';
            return;
        }

        panel.style.display = 'block';

        var html = '<div class="adj-similar-header">' +
            '<h5><i class="fas fa-link"></i> Similar Items</h5>' +
            '<span class="adj-similar-count">' +
            similarItems.length + ' found</span></div>';

        html += '<div class="adj-similar-items-list">';

        similarItems.forEach(function (si, idx) {
            var pct = Math.round(si.similarity * 100);
            var scoreClass = 'adj-similarity-low';
            if (pct >= 70) scoreClass = 'adj-similarity-high';
            else if (pct >= 50) scoreClass = 'adj-similarity-medium';

            var metaHtml = '';
            if (si.decision === 'completed') {
                metaHtml += '<span class="adj-badge adj-badge-success">Decided</span>';
            } else if (si.consensus_label) {
                metaHtml += '<span class="adj-badge adj-badge-info">' +
                    AdjudicationForms.escapeHtml(si.consensus_label) + '</span>';
            }

            if (si.overall_agreement !== null && si.overall_agreement !== undefined) {
                metaHtml += getAgreementBadge(si.overall_agreement);
            }

            html += '<div class="adj-similar-item" data-similar-id="' +
                AdjudicationForms.escapeHtml(si.instance_id) + '">' +
                '<div class="adj-similarity-score ' + scoreClass + '">' +
                pct + '%</div>' +
                '<div class="adj-similar-info">' +
                '<div class="adj-similar-info-id">' +
                AdjudicationForms.escapeHtml(si.instance_id) + '</div>' +
                '<div class="adj-similar-preview">' +
                AdjudicationForms.escapeHtml(si.text_preview || '') + '</div>' +
                '</div>' +
                '<div class="adj-similar-meta">' + metaHtml + '</div>' +
                '</div>';
        });

        html += '</div>';
        panel.innerHTML = html;

        // Click handler: navigate to item in queue
        panel.querySelectorAll('.adj-similar-item').forEach(function (el) {
            el.addEventListener('click', function () {
                var targetId = el.getAttribute('data-similar-id');
                var idx = queue.findIndex(function (q) {
                    return q.instance_id === targetId;
                });
                if (idx >= 0) {
                    selectQueueItem(idx);
                }
            });
        });
    }

    /**
     * Render annotator signal badges (Phase 3)
     */
    //: What each flag actually measures, in words, because the badge sits
    //: beside a per-scheme agreement percentage and the bare type name reads as
    //: a claim about that number. "low agreement" on a scheme both annotators
    //: agreed on 100% is a direct contradiction of the figure next to it -- the
    //: flag is about the annotator's record across every item, not this scheme.
    //: Every one of these is per annotator, and none is per scheme.
    var FLAG_LABELS = {
        unusually_fast: 'unusually fast on this item',
        fast_decision: 'fast decision on this item',
        excessive_changes: 'many edits on this item',
        low_agreement: 'low agreement across all items',
        similar_item_inconsistency: 'differs on similar items'
    };

    function flagLabel(type) {
        return FLAG_LABELS[type] || String(type || '').replace(/_/g, ' ');
    }

    /**
     * Mark answers that came from a declared machine rater.
     *
     * `origins` maps an annotator (or, under show_annotator_names: false, the
     * alias the server gave them) to a description such as
     * "pipeline_a 2.1.0 db refdb-2024-03 (tool)". Only machines are listed;
     * everyone else is a person. The badge goes on the response card and on
     * the chip beside each choice, because the chip is where the adjudicator
     * picks whose answer to adopt.
     */
    function renderAnnotatorOrigins(origins) {
        document.querySelectorAll('.adj-origin-badge').forEach(function (el) {
            el.remove();
        });
        if (!origins) return;

        Object.keys(origins).forEach(function (userId) {
            var description = String(origins[userId] || '');
            var match = /\(([^()]+)\)\s*$/.exec(description);
            var kind = match ? match[1] : 'machine';
            var selector = '[data-annotator="' + CSS.escape(userId) + '"]';

            function badge() {
                var el = document.createElement('span');
                el.className = 'adj-origin-badge';
                el.textContent = kind;
                el.title = description;
                el.setAttribute('aria-label', 'Machine rater: ' + description);
                return el;
            }

            document.querySelectorAll('.adj-annotator-card' + selector +
                ' .adj-annotator-name').forEach(function (name) {
                name.appendChild(badge());
            });
            document.querySelectorAll('.adj-annotator-chip' + selector)
                .forEach(function (chip) {
                    chip.appendChild(badge());
                });
        });
    }

    function renderAnnotatorSignals(signalsData) {
        if (!signalsData) return;

        Object.keys(signalsData).forEach(function (userId) {
            var signals = signalsData[userId];
            if (!signals || !signals.flags || signals.flags.length === 0) return;

            // Find the annotator card(s) for this user
            var cards = document.querySelectorAll(
                '.adj-annotator-card[data-annotator="' + userId + '"]'
            );

            cards.forEach(function (card) {
                // Remove any existing signal badges
                var existing = card.querySelector('.adj-signal-flags');
                if (existing) existing.remove();

                var flagsDiv = document.createElement('div');
                flagsDiv.className = 'adj-signal-flags';

                signals.flags.forEach(function (flag) {
                    var badge = document.createElement('span');
                    badge.className = 'adj-signal-badge adj-signal-' +
                        (flag.severity || 'medium');
                    badge.title = flag.message || '';
                    badge.innerHTML = '<i class="fas fa-exclamation-triangle"></i> ' +
                        AdjudicationForms.escapeHtml(flagLabel(flag.type));
                    flagsDiv.appendChild(badge);
                });

                card.appendChild(flagsDiv);
            });
        });
    }

    /**
     * Bind filter button events
     */
    function bindFilters() {
        document.querySelectorAll('.adj-filter-btn').forEach(function (btn) {
            btn.addEventListener('click', function () {
                document.querySelectorAll('.adj-filter-btn').forEach(function (b) {
                    b.classList.remove('active');
                    b.setAttribute('aria-pressed', 'false');
                });
                this.classList.add('active');
                this.setAttribute('aria-pressed', 'true');

                currentFilter = this.dataset.filter || 'pending';
                loadQueue(currentFilter === 'all' ? null : currentFilter);
            });
        });
        var refreshBtn = document.getElementById('adj-refresh-btn');
        if (refreshBtn) {
            refreshBtn.addEventListener('click', function () {
                if (refreshBtn.getAttribute('aria-busy') === 'true') return;
                refreshBtn.setAttribute('aria-busy', 'true');
                var done = function () { refreshBtn.removeAttribute('aria-busy'); };
                loadQueue(currentFilter === 'all' ? null : currentFilter, true)
                    .then(done, done);
            });
        }
    }

    // Initialize on DOM ready
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
