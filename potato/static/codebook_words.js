/* Words page (/codebook/words): word frequency and keyword in context.
 *
 * The frequency list covers all the text the viewer may read, or only the
 * passages coded with one code. A word in the list opens its concordance.
 * All rendering builds DOM nodes; no server text reaches innerHTML.
 */
(function () {
    "use strict";

    var boot = window.CodebookWords || {};
    var PREFIX = boot.prefix || "";
    var API = PREFIX + "/api/codebook";

    function $(id) { return document.getElementById(id); }

    function el(tag, cls, text) {
        var node = document.createElement(tag);
        if (cls) { node.className = cls; }
        if (text !== undefined && text !== null) { node.textContent = String(text); }
        return node;
    }

    function getJSON(url) {
        return fetch(url, {credentials: "same-origin"}).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (d) {
                if (!r.ok) { throw new Error(d.error || ("HTTP " + r.status)); }
                return d;
            });
        });
    }

    function toast(message) {
        var t = $("cbs-toast");
        t.textContent = message;
        t.hidden = false;
        clearTimeout(toast._timer);
        toast._timer = setTimeout(function () { t.hidden = true; }, 4000);
    }

    // ---- frequency -------------------------------------------------------

    function loadCodes() {
        return getJSON(API + "/segments?facets=1&limit=1").then(function (d) {
            var select = $("cbw-code");
            (d.codes || []).forEach(function (c) {
                var opt = el("option", null, "Passages coded " + c.name + " (" + c.schema + ")");
                opt.value = c.code;
                select.appendChild(opt);
            });
        }).catch(function () { /* the list still works on all text */ });
    }

    function loadWords() {
        var params = new URLSearchParams({limit: "200"});
        if ($("cbw-code").value) { params.set("code", $("cbw-code").value); }
        if (!$("cbw-stop").checked) { params.set("stopwords", "0"); }
        $("cbw-summary").textContent = "Loading…";
        getJSON(API + "/words?" + params.toString()).then(function (d) {
            var body = $("cbw-table").querySelector("tbody");
            body.textContent = "";
            $("cbw-summary").textContent = d.words.length
                ? d.tokens + " words in " + d.items + " item" + (d.items === 1 ? "" : "s")
                  + ", " + d.distinct + " distinct."
                : (d.code ? "No passages are coded with this code yet." : "No text to count.");
            d.words.forEach(function (w) {
                var tr = el("tr");
                var th = el("th");
                th.scope = "row";
                var b = el("button", "cbw-word", w.word);
                b.type = "button";
                b.addEventListener("click", function () {
                    $("cbw-q").value = w.word;
                    loadKwic(w.word);
                });
                th.appendChild(b);
                tr.appendChild(th);
                tr.appendChild(el("td", "cbw-num", w.count));
                tr.appendChild(el("td", "cbw-num", w.documents));
                body.appendChild(tr);
            });
        }).catch(function (err) {
            $("cbw-summary").textContent = "Could not count words: " + err.message;
        });
    }

    // ---- concordance -----------------------------------------------------

    function openItem(position) {
        fetch(PREFIX + "/annotate", {
            method: "POST", credentials: "same-origin",
            headers: {"Content-Type": "application/json", "X-Potato-Navigation": "1"},
            body: JSON.stringify({action: "go_to", go_to: position}),
        }).then(function (r) {
            if (r.ok) { window.location.href = PREFIX + "/annotate"; return; }
            toast("Could not open that item. Finish the required questions on your current item first.");
        });
    }

    function loadKwic(q) {
        var list = $("cbw-lines");
        list.textContent = "";
        $("cbw-kwic-summary").textContent = "Searching…";
        getJSON(API + "/kwic?" + new URLSearchParams({q: q, limit: "300"}).toString()).then(function (d) {
            $("cbw-kwic-summary").textContent = d.total
                ? d.total + " occurrence" + (d.total === 1 ? "" : "s") + " in " + d.items + " item"
                  + (d.items === 1 ? "" : "s") + (d.truncated ? "; showing the first " + d.lines.length : "") + "."
                : "“" + q + "” does not occur in the text you can read.";
            d.lines.forEach(function (line) {
                var li = el("li", "cbw-line");
                var before = el("span", "cbw-before");
                before.appendChild(el("span", null, line.before));
                li.appendChild(before);
                li.appendChild(el("mark", null, line.text));
                li.appendChild(el("span", "cbw-after", line.after));
                var where = el("span", "cbw-item");
                if (typeof line.position === "number" && boot.signedIn) {
                    var go = el("button", "cbs-go", "Item " + line.instance_id);
                    go.type = "button";
                    go.title = "Open this item";
                    go.addEventListener("click", function () { openItem(line.position); });
                    where.appendChild(go);
                } else {
                    where.textContent = "Item " + line.instance_id;
                }
                li.appendChild(where);
                list.appendChild(li);
            });
        }).catch(function (err) {
            $("cbw-kwic-summary").textContent = "Could not search: " + err.message;
        });
    }

    function init() {
        $("cbw-code").addEventListener("change", loadWords);
        $("cbw-stop").addEventListener("change", loadWords);
        $("cbw-form").addEventListener("submit", function (e) { e.preventDefault(); loadWords(); });
        $("cbw-kwic-form").addEventListener("submit", function (e) {
            e.preventDefault();
            var q = $("cbw-q").value.trim();
            if (q) { loadKwic(q); }
        });
        var start = new URLSearchParams(window.location.search);
        if (start.get("code")) {
            loadCodes().then(function () { $("cbw-code").value = start.get("code"); loadWords(); });
        } else {
            loadCodes();
            loadWords();
        }
        if (start.get("q")) { $("cbw-q").value = start.get("q"); loadKwic(start.get("q")); }
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init);
    } else {
        init();
    }
}());
