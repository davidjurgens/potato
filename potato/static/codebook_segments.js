/* Coded segments page (/codebook/segments).
 *
 * Lists every passage coded with a code, across items, with the words
 * around it. Filters: code, coder (admins), case, case/item attribute.
 * The filter state lives in the query string, so a view can be linked.
 * All rendering builds DOM nodes; no server text reaches innerHTML.
 */
(function () {
    "use strict";

    var boot = window.CodebookSegments || {};
    var PREFIX = boot.prefix || "";
    var API = PREFIX + "/api/codebook/segments";
    var PAGE = 100;

    var state = {
        code: "", coder: "", kase: "", attribute: "", value: "",
        offset: 0,
    };
    var facets = null;
    var colors = {};
    var codeCounts = [];
    var scope = "own";

    function $(id) { return document.getElementById(id); }

    function el(tag, cls, text) {
        var node = document.createElement(tag);
        if (cls) { node.className = cls; }
        if (text !== undefined && text !== null) { node.textContent = String(text); }
        return node;
    }

    function toast(message, warn) {
        var t = $("cbs-toast");
        t.textContent = message;
        t.classList.toggle("is-warn", !!warn);
        t.hidden = false;
        clearTimeout(toast._timer);
        toast._timer = setTimeout(function () { t.hidden = true; }, 4000);
    }

    // ---- URL state -------------------------------------------------------

    function readUrl() {
        var q = new URLSearchParams(window.location.search);
        state.code = q.get("code") || "";
        state.coder = q.get("coder") || "";
        state.kase = q.get("case") || "";
        state.attribute = q.get("attribute") || "";
        state.value = q.get("value") || "";
    }

    function writeUrl() {
        var q = new URLSearchParams();
        if (state.code) { q.set("code", state.code); }
        if (state.coder) { q.set("coder", state.coder); }
        if (state.kase) { q.set("case", state.kase); }
        if (state.attribute) { q.set("attribute", state.attribute); }
        if (state.value) { q.set("value", state.value); }
        var qs = q.toString();
        history.replaceState(null, "", window.location.pathname + (qs ? "?" + qs : ""));
    }

    function query(extra) {
        var q = new URLSearchParams();
        if (state.code) { q.set("code", state.code); }
        if (state.coder) { q.append("coder", state.coder); }
        if (state.kase) { q.set("case", state.kase); }
        if (state.attribute) {
            q.set("attribute", state.attribute);
            if (state.value) { q.set("value", state.value); }
        }
        q.set("limit", String(PAGE));
        q.set("offset", String(state.offset));
        Object.keys(extra || {}).forEach(function (k) { q.set(k, extra[k]); });
        return API + "?" + q.toString();
    }

    // ---- code list -------------------------------------------------------

    function colorFor(name) {
        return colors[name] || "";
    }

    function codeButton(code, label, count, color) {
        var li = el("li");
        var btn = el("button", "cbs-code-btn");
        btn.type = "button";
        btn.setAttribute("data-code", code);
        btn.setAttribute("aria-pressed", String(state.code === code));
        var dot = el("span", "cbs-dot");
        dot.setAttribute("aria-hidden", "true");
        if (color) { dot.style.setProperty("--cbs-dot", color); }
        if (code) { btn.appendChild(dot); }
        btn.appendChild(el("span", "cbs-code-name", label));
        btn.appendChild(el("span", "cbs-count", count));
        btn.addEventListener("click", function () {
            state.code = code;
            state.offset = 0;
            load(false);
        });
        li.appendChild(btn);
        return li;
    }

    function renderCodes() {
        var list = $("cbs-code-list");
        var needle = ($("cbs-code-filter").value || "").trim().toLowerCase();
        list.textContent = "";
        var total = codeCounts.reduce(function (n, c) { return n + c.count; }, 0);
        if (!needle) { list.appendChild(codeButton("", "All codes", total, "")); }

        var schemes = {};
        codeCounts.forEach(function (c) {
            (schemes[c.schema] = schemes[c.schema] || []).push(c);
        });
        var names = Object.keys(schemes).sort();
        var shown = 0;
        names.forEach(function (schema) {
            var rows = schemes[schema].filter(function (c) {
                return !needle || c.name.toLowerCase().indexOf(needle) !== -1;
            });
            if (!rows.length) { return; }
            if (names.length > 1) {
                var head = el("li", "cbs-scheme-head", schema);
                head.setAttribute("role", "presentation");
                list.appendChild(head);
            }
            rows.forEach(function (c) {
                list.appendChild(codeButton(c.code, c.name, c.count, colorFor(c.name)));
                shown += 1;
            });
        });
        if (!shown && needle) {
            list.appendChild(el("li", "cbs-empty", "No code matches."));
        }
    }

    // ---- filters ---------------------------------------------------------

    function fillSelect(select, options, current) {
        while (select.options.length > 1) { select.remove(1); }
        options.forEach(function (o) {
            var opt = el("option", null, o.label);
            opt.value = o.value;
            if (o.value === current) { opt.selected = true; }
            select.appendChild(opt);
        });
    }

    function renderFilters(data) {
        var coders = data.coders || [];
        var coderWrap = $("cbs-coder-wrap");
        coderWrap.hidden = !(scope === "all" && coders.length > 1);
        fillSelect($("cbs-coder"), coders.map(function (c) {
            return {value: c, label: c};
        }), state.coder);

        if (facets) {
            var cases = facets.cases || [];
            $("cbs-case-wrap").hidden = !cases.length;
            fillSelect($("cbs-case"), cases.map(function (c) {
                return {value: String(c.id), label: c.name};
            }), state.kase);
            var dl = $("cbs-attr-keys");
            dl.textContent = "";
            (facets.attributes || []).forEach(function (key) {
                var opt = el("option");
                opt.value = key;
                dl.appendChild(opt);
            });
        }
        $("cbs-attr").value = state.attribute;
        $("cbs-value").value = state.value;
    }

    // ---- segments --------------------------------------------------------

    function segmentNode(seg) {
        var li = el("li", "cbs-seg");
        var color = colorFor(seg.name);
        if (color) { li.style.setProperty("--cbs-dot", color); }

        var head = el("div", "cbs-seg-head");
        var dot = el("span", "cbs-dot");
        dot.setAttribute("aria-hidden", "true");
        head.appendChild(dot);
        head.appendChild(el("span", "cbs-seg-code", seg.name));
        head.appendChild(el("span", "cbs-seg-item", "Item " + seg.instance_id));
        if (seg.case_name) { head.appendChild(el("span", "cbs-tag", seg.case_name)); }
        if (seg.kind === "item") { head.appendChild(el("span", "cbs-tag", "Whole item")); }
        if (scope === "all") { head.appendChild(el("span", null, seg.coder)); }
        head.appendChild(el("span", "cbs-seg-spacer"));
        if (typeof seg.position === "number" && boot.signedIn) {
            var go = el("button", "cbs-go", "Open item " + (seg.position + 1));
            go.type = "button";
            go.addEventListener("click", function () { openItem(seg.position); });
            head.appendChild(go);
        }
        li.appendChild(head);

        var quote = el("p", "cbs-quote");
        if (seg.stale_offsets) {
            quote.appendChild(el("span", "cbs-ctx",
                "This span's offsets no longer fit the item's text."));
        } else if (seg.kind === "span") {
            if (seg.before) {
                quote.appendChild(el("span", "cbs-ctx",
                    (seg.before.length >= 80 ? "…" : "") + seg.before));
            }
            quote.appendChild(el("mark", null, seg.text));
            if (seg.after) {
                quote.appendChild(el("span", "cbs-ctx",
                    seg.after + (seg.after.length >= 80 ? "…" : "")));
            }
        } else {
            quote.appendChild(el("span", "cbs-ctx", seg.text || "(no text)"));
        }
        li.appendChild(quote);
        return li;
    }

    function renderSegments(data, append) {
        var list = $("cbs-list");
        if (!append) { list.textContent = ""; }
        (data.segments || []).forEach(function (seg) {
            list.appendChild(segmentNode(seg));
        });
        var shown = list.children.length;
        var summary = $("cbs-summary");
        if (!data.total) {
            summary.textContent = "";
            list.appendChild(el("li", "cbs-empty",
                state.code ? "No segments for this code under these filters."
                           : "No coded segments under these filters."));
        } else {
            summary.textContent = data.total === 1 ? "1 segment"
                : (shown < data.total
                    ? "Showing " + shown + " of " + data.total + " segments"
                    : data.total + " segments");
        }
        $("cbs-more").hidden = shown >= (data.total || 0);
    }

    function load(append) {
        writeUrl();
        var extra = facets ? {} : {facets: "1"};
        $("cbs-summary").textContent = append ? $("cbs-summary").textContent : "Loading…";
        return fetch(query(extra), {credentials: "same-origin"})
            .then(function (r) {
                if (!r.ok) {
                    return r.json().catch(function () { return {}; }).then(function (d) {
                        throw new Error(d.error || ("HTTP " + r.status));
                    });
                }
                return r.json();
            })
            .then(function (data) {
                scope = data.scope || "own";
                if (data.facets) {
                    facets = data.facets;
                    colors = facets.colors || {};
                }
                codeCounts = data.codes || [];
                renderCodes();
                renderFilters(data);
                renderSegments(data, append);
            })
            .catch(function (err) {
                $("cbs-summary").textContent = "Could not load segments: " + err.message;
            });
    }

    // ---- jump to item ----------------------------------------------------

    function openItem(position) {
        fetch(PREFIX + "/annotate", {
            method: "POST",
            credentials: "same-origin",
            headers: {"Content-Type": "application/json", "X-Potato-Navigation": "1"},
            body: JSON.stringify({action: "go_to", go_to: position}),
        }).then(function (r) {
            if (r.ok) {
                window.location.href = PREFIX + "/annotate";
                return;
            }
            return r.json().catch(function () { return {}; }).then(function (d) {
                toast(d.message || d.error
                      || "Could not open that item. Finish the required questions on your current item first.",
                      true);
            });
        }).catch(function () {
            toast("Could not open that item.", true);
        });
    }

    // ---- wiring ----------------------------------------------------------

    function init() {
        readUrl();
        $("cbs-code-filter").addEventListener("input", renderCodes);
        $("cbs-filters").addEventListener("submit", function (e) {
            e.preventDefault();
            state.coder = $("cbs-coder").value;
            state.kase = $("cbs-case").value;
            state.attribute = $("cbs-attr").value.trim();
            state.value = $("cbs-value").value.trim();
            state.offset = 0;
            load(false);
        });
        ["cbs-coder", "cbs-case"].forEach(function (id) {
            $(id).addEventListener("change", function () {
                $("cbs-filters").requestSubmit();
            });
        });
        $("cbs-clear").addEventListener("click", function () {
            state.coder = state.kase = state.attribute = state.value = "";
            state.offset = 0;
            load(false);
        });
        $("cbs-more").addEventListener("click", function () {
            state.offset = $("cbs-list").querySelectorAll(".cbs-seg").length;
            load(true);
        });
        load(false);
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init);
    } else {
        init();
    }
}());
