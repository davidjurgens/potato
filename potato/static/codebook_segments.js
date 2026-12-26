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
        var names = Object.keys(schemes).sort(new Intl.Collator().compare);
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
                    setupAuto();
                }
                codeCounts = data.codes || [];
                renderCodes();
                loadCodeMemos();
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

    // ---- memos about the selected code -------------------------------------

    var MEMOS = PREFIX + "/api/memos";

    function selectedCodeId() {
        if (!facets || !facets.memos || !state.code) { return null; }
        var name = state.code.split("::").slice(1).join("::") || state.code;
        return (facets.code_ids || {})[name] || null;
    }

    function loadCodeMemos() {
        var panel = $("cbs-code-memos");
        var codeId = selectedCodeId();
        panel.hidden = !codeId;
        if (!codeId) { return; }
        $("cbs-code-memos-h").textContent = "Memos on " + (state.code.split("::").slice(1).join("::") || state.code);
        fetch(MEMOS + "?code_id=" + encodeURIComponent(codeId), {credentials: "same-origin"})
            .then(function (r) { return r.ok ? r.json() : {memos: []}; })
            .then(function (d) {
                var list = $("cbs-memo-list");
                list.textContent = "";
                var memos = d.memos || [];
                if (!memos.length) {
                    list.appendChild(el("li", "cbs-memo-meta", "No memos on this code yet."));
                }
                memos.forEach(function (m) {
                    var li = el("li");
                    var when = new Date((m.created_at || 0) * 1000).toLocaleDateString();
                    li.appendChild(el("div", "cbs-memo-meta",
                        (m.parent_id ? "\u21b3 " : "") + m.created_by + " \u00b7 " + when
                        + (m.visibility === "shared" ? " \u00b7 shared" : " \u00b7 private")));
                    li.appendChild(el("p", "cbs-memo-body", m.body));
                    list.appendChild(li);
                });
            });
    }

    function addCodeMemo(e) {
        e.preventDefault();
        var codeId = selectedCodeId();
        var body = $("cbs-memo-body").value.trim();
        if (!codeId || !body) { return; }
        fetch(MEMOS, {
            method: "POST", credentials: "same-origin",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({code_id: codeId, body: body,
                                  visibility: $("cbs-memo-shared").checked ? "shared" : "private"}),
        }).then(function (r) {
            return r.json().then(function (d) {
                if (!r.ok) { throw new Error(d.error || ("HTTP " + r.status)); }
                $("cbs-memo-body").value = "";
                loadCodeMemos();
            });
        }).catch(function (err) { toast(err.message, true); });
    }

    // ---- auto-code -------------------------------------------------------

    var AUTO = PREFIX + "/api/codebook/autocode";
    var auto = { wired: false, preview: null };

    function kind() {
        var checked = document.querySelector('input[name="cbs-kind"]:checked');
        return checked ? checked.value : "search";
    }

    function autoQuery() {
        return kind() === "speaker" ? $("cbs-auto-speaker").value : $("cbs-auto-q").value.trim();
    }

    function setupAuto() {
        if (!facets || !facets.autocode) { return; }
        $("cbs-auto-toggle").hidden = false;
        if (auto.wired) { return; }
        auto.wired = true;
        var select = $("cbs-auto-code");
        (facets.codes || []).forEach(function (c) {
            var opt = el("option", null, c.code + (c.unit === "item" ? " (whole item)" : ""));
            opt.value = c.code;
            select.appendChild(opt);
        });
        $("cbs-auto-toggle").addEventListener("click", function () {
            var panel = $("cbs-auto");
            panel.hidden = !panel.hidden;
            $("cbs-auto-toggle").setAttribute("aria-expanded", String(!panel.hidden));
            if (!panel.hidden) { loadRuns(); $("cbs-auto-q").focus(); }
        });
        document.querySelectorAll('input[name="cbs-kind"]').forEach(function (r) {
            r.addEventListener("change", function () {
                var speaker = kind() === "speaker";
                $("cbs-auto-q-wrap").hidden = speaker;
                $("cbs-auto-speaker-wrap").hidden = !speaker;
                if (speaker && !$("cbs-auto-speaker").options.length) { loadSpeakers(); }
                $("cbs-auto-result").textContent = "";
            });
        });
        $("cbs-auto-form").addEventListener("submit", function (e) {
            e.preventDefault();
            runPreview();
        });
    }

    function loadSpeakers() {
        fetch(PREFIX + "/api/codebook/speakers", {credentials: "same-origin"})
            .then(function (r) { return r.json(); })
            .then(function (d) {
                var select = $("cbs-auto-speaker");
                select.textContent = "";
                (d.speakers || []).forEach(function (sp) {
                    var opt = el("option", null, sp.name + " (" + sp.turns + " turns)");
                    opt.value = sp.name;
                    select.appendChild(opt);
                });
                if (!select.options.length) {
                    var none = el("option", null, "No \u201cName: words\u201d turns found");
                    none.value = "";
                    select.appendChild(none);
                }
            });
    }

    function jsonOrError(r) {
        return r.json().catch(function () { return {}; }).then(function (d) {
            if (!r.ok) { throw new Error(d.error || ("HTTP " + r.status)); }
            return d;
        });
    }

    function runPreview() {
        var box = $("cbs-auto-result");
        var q = autoQuery();
        if (!q) { box.textContent = kind() === "speaker" ? "Pick a speaker." : "Type a phrase."; return; }
        box.textContent = "Finding matches\u2026";
        var params = new URLSearchParams({kind: kind(), q: q, code: $("cbs-auto-code").value});
        fetch(AUTO + "/preview?" + params.toString(), {credentials: "same-origin"})
            .then(jsonOrError)
            .then(renderPreview)
            .catch(function (err) { box.textContent = err.message; });
    }

    function renderPreview(data) {
        auto.preview = data;
        var box = $("cbs-auto-result");
        box.textContent = "";
        var summary = el("p", "cbs-auto-summary");
        if (!data.total) {
            summary.textContent = "No matches" + (data.out_of_reach
                ? " in your items; " + data.out_of_reach + " other item(s) match, but are not in your queue."
                : ".");
            box.appendChild(summary);
            return;
        }
        summary.textContent = data.total + " match" + (data.total === 1 ? "" : "es") + " in "
            + data.items + " item" + (data.items === 1 ? "" : "s") + ", " + data.new + " not yet coded with "
            + data.code + (data.unit === "item" ? " (applied to the whole item)" : "") + "."
            + (data.out_of_reach ? " " + data.out_of_reach + " other item(s) match but are not in your queue." : "")
            + (data.truncated ? " Showing the first " + data.matches.length + "." : "");
        box.appendChild(summary);

        var byItem = {};
        var order = [];
        data.matches.forEach(function (m) {
            if (!byItem[m.instance_id]) { byItem[m.instance_id] = []; order.push(m.instance_id); }
            byItem[m.instance_id].push(m);
        });
        var list = el("ul", "cbs-auto-items");
        order.forEach(function (iid) {
            var li = el("li", "cbs-auto-item");
            var label = el("label");
            var box2 = el("input");
            box2.type = "checkbox";
            box2.checked = byItem[iid].some(function (m) { return !m.already; });
            box2.value = iid;
            box2.className = "cbs-auto-pick";
            label.appendChild(box2);
            label.appendChild(el("span", null, "Item " + iid));
            if (!byItem[iid][0].in_queue) { label.appendChild(el("span", "cbs-tag", "not in your queue; will be claimed")); }
            li.appendChild(label);
            byItem[iid].forEach(function (m) {
                var line = el("p", "cbs-auto-line");
                if (m.before) { line.appendChild(el("span", "cbs-ctx", (m.before.length >= 60 ? "\u2026" : "") + m.before)); }
                line.appendChild(el("mark", null, m.text));
                if (m.after) { line.appendChild(el("span", "cbs-ctx", m.after + (m.after.length >= 60 ? "\u2026" : ""))); }
                if (m.already) { line.appendChild(el("span", "cbs-tag", " already coded")); }
                li.appendChild(line);
            });
            list.appendChild(li);
        });
        box.appendChild(list);

        var actions = el("div", "cbs-auto-actions");
        var apply = el("button", "cbd-btn cbd-btn-primary", "Apply " + data.code);
        apply.type = "button";
        apply.disabled = !!data.too_many;
        apply.addEventListener("click", runApply);
        actions.appendChild(apply);
        if (data.too_many) {
            actions.appendChild(el("span", "cbs-ctx",
                "More than " + data.max + " matches; narrow the phrase or untick items."));
        }
        box.appendChild(actions);
    }

    function runApply() {
        var data = auto.preview;
        if (!data) { return; }
        var ids = Array.from(document.querySelectorAll(".cbs-auto-pick:checked")).map(function (b) { return b.value; });
        if (!ids.length) { toast("Tick at least one item.", true); return; }
        fetch(AUTO, {
            method: "POST", credentials: "same-origin",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({kind: data.kind, q: data.query, code: data.code, instance_ids: ids}),
        }).then(jsonOrError).then(function (res) {
            var msg = "Coded " + res.coded + " match" + (res.coded === 1 ? "" : "es") + " in " + res.items
                + " item" + (res.items === 1 ? "" : "s") + ".";
            if (res.already_coded) { msg += " " + res.already_coded + " were already coded."; }
            if (res.refused && res.refused.length) { msg += " " + res.refused.length + " item(s) could not be coded: " + res.refused[0].error; }
            toast(msg, !!(res.refused && res.refused.length));
            $("cbs-auto-result").textContent = "";
            auto.preview = null;
            loadRuns();
            state.offset = 0;
            load(false);
        }).catch(function (err) { toast(err.message, true); });
    }

    function loadRuns() {
        fetch(AUTO + "/runs", {credentials: "same-origin"})
            .then(jsonOrError)
            .then(function (d) {
                var box = $("cbs-auto-runs");
                box.textContent = "";
                var runs = (d.runs || []).slice(0, 8);
                if (!runs.length) { return; }
                box.appendChild(el("strong", null, "Your recent runs"));
                var ul = el("ul");
                runs.forEach(function (run) {
                    var li = el("li");
                    li.appendChild(el("span", null, run.code + " \u2190 "
                        + (run.kind === "speaker" ? "speaker " : "") + "\u201c" + run.query + "\u201d"));
                    li.appendChild(el("span", "cbs-ctx", run.coded + " in " + run.items + " item(s)"));
                    if (run.undone) {
                        li.appendChild(el("span", "cbs-tag", "undone"));
                    } else {
                        var b = el("button", "cbs-go", "Undo");
                        b.type = "button";
                        b.addEventListener("click", function () { undoRun(run.run_id); });
                        li.appendChild(b);
                    }
                    ul.appendChild(li);
                });
                box.appendChild(ul);
            })
            .catch(function () { /* the panel still works without the list */ });
    }

    function undoRun(id) {
        fetch(AUTO + "/" + encodeURIComponent(id) + "/undo", {method: "POST", credentials: "same-origin"})
            .then(jsonOrError)
            .then(function (res) {
                toast("Removed " + res.removed + " coding" + (res.removed === 1 ? "" : "s") + ".");
                loadRuns();
                state.offset = 0;
                load(false);
            })
            .catch(function (err) { toast(err.message, true); });
    }

    // ---- wiring ----------------------------------------------------------

    function init() {
        readUrl();
        $("cbs-code-filter").addEventListener("input", renderCodes);
        $("cbs-memo-form").addEventListener("submit", addCodeMemo);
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
