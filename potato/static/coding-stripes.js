/* Coding stripes: a margin beside the text with one column per code, and a
 * bar in that column wherever the code covers the text, as NVivo and MAXQDA
 * draw them. Overlapping codes, which stack inline and are hard to read
 * there, sit side by side in the margin.
 *
 * Opt-in per project with the "Coding stripes" switch above the span
 * questions; off by default. Drawn from the span highlights already on the
 * page, so it reads no data of its own; a layer hidden with "Show layers"
 * is left out. Hovering a bar outlines its passage.
 */
(function () {
    "use strict";

    var COL = 9;          // px per code column, at most
    var MIN_COL = 4;      // narrower than this, stripes are not drawn
    var GAP = 3;

    function key() {
        var project = (window.config && window.config.annotation_task_name) || document.title || "potato";
        return "potato-coding-stripes:" + project;
    }

    function enabled() {
        try { return window.localStorage.getItem(key()) === "1"; } catch (e) { return false; }
    }

    function setEnabled(on) {
        try { window.localStorage.setItem(key(), on ? "1" : "0"); } catch (e) { /* page only */ }
    }

    function textBox() { return document.getElementById("text-content"); }

    function overlays() {
        var host = document.getElementById("span-overlays");
        if (!host) { return []; }
        return Array.from(host.querySelectorAll(".span-overlay-pure[data-annotation-id]"))
            .filter(function (o) { return getComputedStyle(o).display !== "none"; });
    }

    function colourOf(overlay) {
        var style = getComputedStyle(overlay);
        var c = style.borderTopColor && style.borderTopWidth !== "0px" ? style.borderTopColor : "";
        if (!c || c === "rgba(0, 0, 0, 0)") { c = style.backgroundColor; }
        return c || "#999";
    }

    var applied = 0;      // margin width reserved beside the text, px

    function clear() {
        var old = document.getElementById("coding-stripes");
        if (old) { old.remove(); }
        var legend = document.getElementById("coding-stripes-legend");
        if (legend) { legend.remove(); }
    }

    /* Reserve `width` px beside the text. The text reflows into the narrower
     * box, so the highlights (positioned for the old width) are redrawn by
     * span-core's resize handler; the redraw changes the overlays, which
     * redraws the stripes at the same width, and it settles. */
    function reserve(box, width) {
        if (width === applied) { return; }
        applied = width;
        if (width) {
            box.classList.add("has-coding-stripes");
            box.style.setProperty("--stripes-width", width + "px");
        } else {
            box.classList.remove("has-coding-stripes");
            box.style.removeProperty("--stripes-width");
        }
        window.dispatchEvent(new Event("resize"));
    }

    function draw() {
        clear();
        var box = textBox();
        if (!box) { return; }
        if (!enabled()) { reserve(box, 0); return; }
        var base = box.getBoundingClientRect();
        // annotation id -> {code, colour, top, bottom}
        var spans = {};
        overlays().forEach(function (o) {
            var id = o.dataset.annotationId;
            var code = (o.dataset.schema ? o.dataset.schema + "::" : "") + (o.dataset.label || "");
            // The overlay is a wrapper; its segments (one per line) are the
            // visible highlight, and the wrapper itself measures 0 high.
            var parts = [o].concat(Array.from(o.querySelectorAll("*")));
            parts.forEach(function (part) {
                var r = part.getBoundingClientRect();
                if (!r.height || !r.width) { return; }
                var s = spans[id] || (spans[id] = {code: code, label: o.dataset.label || "",
                                                  colour: colourOf(part), top: Infinity,
                                                  bottom: -Infinity});
                s.top = Math.min(s.top, r.top - base.top);
                s.bottom = Math.max(s.bottom, r.bottom - base.top);
            });
        });
        var list = Object.keys(spans).map(function (id) { return Object.assign({id: id}, spans[id]); });
        if (!list.length) { reserve(box, 0); return; }
        var codes = [];
        list.forEach(function (s) { if (codes.indexOf(s.code) === -1) { codes.push(s.code); } });
        codes.sort(new Intl.Collator().compare);   // accented and non-Latin names in reading order
        // At most a quarter of the space the text has, so a long codebook
        // on a narrow screen does not squeeze the text: columns narrow to
        // fit, and below MIN_COL there is only the legend.
        var room = (box.parentNode && box.parentNode.clientWidth) || box.clientWidth + applied;
        var cap = Math.floor(room / 4);
        var col = Math.min(COL, Math.floor((cap - GAP * 2) / codes.length));
        if (col < MIN_COL) {
            reserve(box, 0);
            showLegend(box, "Too many codes for stripes at this width (" + codes.length
                + "). Codes here: " + names(codes));
            return;
        }
        var width = codes.length * col + GAP * 2;

        reserve(box, width);
        var margin = document.createElement("div");
        margin.id = "coding-stripes";
        margin.className = "coding-stripes";
        margin.setAttribute("aria-hidden", "true");
        margin.style.width = width + "px";
        list.forEach(function (s) {
            var bar = document.createElement("div");
            bar.className = "coding-stripe";
            bar.style.left = (GAP + codes.indexOf(s.code) * col) + "px";
            bar.style.width = Math.max(2, col - 3) + "px";
            bar.style.top = s.top + "px";
            bar.style.height = Math.max(4, s.bottom - s.top) + "px";
            bar.style.background = s.colour;
            bar.title = s.label;
            bar.addEventListener("mouseenter", function () { mark(s.id, true); });
            bar.addEventListener("mouseleave", function () { mark(s.id, false); });
            margin.appendChild(bar);
        });
        box.appendChild(margin);

        // The legend says in text what the colours say: which column is which.
        showLegend(box, "Stripes, left to right: " + names(codes));
    }

    function names(codes) {
        return codes.map(function (c) { return c.split("::").pop(); }).join(", ");
    }

    function showLegend(box, text) {
        var legend = document.createElement("p");
        legend.id = "coding-stripes-legend";
        legend.className = "coding-stripes-legend";
        legend.textContent = text;
        box.parentNode.insertBefore(legend, box.nextSibling);
    }

    function mark(id, on) {
        document.querySelectorAll('#span-overlays [data-annotation-id="' + CSS.escape(id) + '"]')
            .forEach(function (o) { o.classList.toggle("coding-stripe-focus", on); });
    }

    var pending = null;
    function schedule() {
        if (pending) { cancelAnimationFrame(pending); }
        pending = requestAnimationFrame(function () { pending = null; draw(); });
    }

    function addSwitch() {
        if (document.getElementById("coding-stripes-switch")) { return true; }
        var forms = document.querySelectorAll(".annotation-form.span[data-schema-name]");
        if (!forms.length || !textBox()) { return false; }
        var label = document.createElement("label");
        label.id = "coding-stripes-switch";
        label.className = "span-layers-option coding-stripes-switch";
        var box = document.createElement("input");
        box.type = "checkbox";
        box.checked = enabled();
        box.addEventListener("change", function () { setEnabled(box.checked); schedule(); });
        label.appendChild(box);
        label.appendChild(document.createTextNode(" Coding stripes"));
        var bar = document.getElementById("span-layers-bar");
        if (bar) {
            bar.appendChild(label);
        } else {
            var wrap = document.createElement("div");
            wrap.className = "span-layers-bar coding-stripes-bar";
            wrap.appendChild(label);
            forms[0].parentNode.insertBefore(wrap, forms[0]);
        }
        return true;
    }

    function start() {
        var watching = false;
        function attach() {
            var host = document.getElementById("span-overlays");
            if (!host || watching) { return; }
            watching = true;
            new MutationObserver(schedule).observe(host, {childList: true, subtree: true,
                                                         attributes: true, attributeFilter: ["style", "class"]});
        }
        function tryAll() {
            var ok = addSwitch();
            attach();
            schedule();
            return ok && watching;
        }
        if (!tryAll() && window.MutationObserver) {
            var obs = new MutationObserver(function () { if (tryAll()) { obs.disconnect(); } });
            obs.observe(document.body, {childList: true, subtree: true});
            setTimeout(function () { obs.disconnect(); }, 15000);
        }
        window.addEventListener("resize", schedule);
        // A layer hidden or shown changes which overlays count.
        document.addEventListener("change", function (e) {
            if (e.target && e.target.closest && e.target.closest("#span-layers-bar")) { schedule(); }
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start);
    } else {
        start();
    }
    window.PotatoCodingStripes = { draw: draw };
}());
