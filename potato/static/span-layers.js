/* Span layers: show or hide each span scheme's highlights.
 *
 * An item marked up in several span schemes (entities, sentiment, codes...)
 * draws every layer on top of the others. With two or more span schemes on
 * the page, a "Show layers" bar above the first span question lets the
 * annotator turn each layer's highlights off and on. It hides highlights
 * only: the annotations stay, and saving is unaffected. The choice is kept
 * per project in this browser.
 *
 * Self-gating: with fewer than two span schemes it does nothing, so the
 * script is included on every annotation page.
 */
(function () {
    "use strict";

    var STYLE_ID = "span-layer-visibility";

    function spanForms() {
        return Array.from(document.querySelectorAll(".annotation-form.span[data-schema-name]"));
    }

    function storageKey() {
        var project = (window.config && (window.config.annotation_task_name
            || window.config.project)) || document.title || "potato";
        return "potato-span-layers:" + project;
    }

    function readHidden() {
        try {
            var raw = window.localStorage.getItem(storageKey());
            var list = raw ? JSON.parse(raw) : [];
            return Array.isArray(list) ? list : [];
        } catch (e) {
            return [];
        }
    }

    function writeHidden(hidden) {
        try {
            window.localStorage.setItem(storageKey(), JSON.stringify(hidden));
        } catch (e) { /* private mode: the choice lasts for this page */ }
    }

    function cssString(value) {
        return '"' + String(value).replace(/["\\]/g, "\\$&") + '"';
    }

    function applyHidden(hidden) {
        var style = document.getElementById(STYLE_ID);
        if (!style) {
            style = document.createElement("style");
            style.id = STYLE_ID;
            document.head.appendChild(style);
        }
        style.textContent = hidden.map(function (schema) {
            var sel = "[data-schema=" + cssString(schema) + "]";
            return ".span-overlay-pure" + sel + ", .span-overlay-ai" + sel
                + ", .span-overlay" + sel + " { display: none !important; }";
        }).join("\n");
    }

    function build() {
        var forms = spanForms();
        if (forms.length < 2 || document.getElementById("span-layers-bar")) { return; }
        var schemas = forms.map(function (f) { return f.getAttribute("data-schema-name"); });
        var hidden = readHidden().filter(function (s) { return schemas.indexOf(s) !== -1; });

        var bar = document.createElement("fieldset");
        bar.id = "span-layers-bar";
        bar.className = "span-layers-bar";
        var legend = document.createElement("legend");
        legend.textContent = "Show layers";
        bar.appendChild(legend);
        forms.forEach(function (form) {
            var schema = form.getAttribute("data-schema-name");
            var title = form.querySelector(".annotation-form-title, legend, h3, .schema-description");
            var label = document.createElement("label");
            label.className = "span-layers-option";
            var box = document.createElement("input");
            box.type = "checkbox";
            box.checked = hidden.indexOf(schema) === -1;
            box.dataset.schema = schema;
            box.addEventListener("change", function () {
                var now = readHidden().filter(function (s) { return s !== schema; });
                if (!box.checked) { now.push(schema); }
                writeHidden(now);
                applyHidden(now.filter(function (s) { return schemas.indexOf(s) !== -1; }));
            });
            label.appendChild(box);
            var described = title && title.textContent.trim();
            var text = described || schema;
            if (Array.from(text).length > 40) {
                text = Array.from(text).slice(0, 40).join("").replace(/\s+\S*$/, "") + "\u2026";
            }
            label.title = described ? described + " (" + schema + ")" : schema;
            label.appendChild(document.createTextNode(" " + text));
            bar.appendChild(label);
        });
        forms[0].parentNode.insertBefore(bar, forms[0]);
        applyHidden(hidden);
    }

    // The forms are generated after the page loads (annotation.js), so watch
    // for them rather than look once.
    function start() {
        build();
        if (document.getElementById("span-layers-bar") || !window.MutationObserver) { return; }
        var observer = new MutationObserver(function () {
            build();
            if (document.getElementById("span-layers-bar")) { observer.disconnect(); }
        });
        observer.observe(document.body, {childList: true, subtree: true});
        // Pages with one span scheme never build the bar; stop watching.
        setTimeout(function () { observer.disconnect(); }, 15000);
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start);
    } else {
        start();
    }
    window.PotatoSpanLayers = { build: build };
}());
